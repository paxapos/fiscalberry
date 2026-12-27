import configparser
import contextlib
import logging
import os
import tempfile
import threading
import time

# Logger de la stdlib a propósito, no getLogger() de fiscalberry_logger: ese
# módulo importa Configberry para resolver la ruta del log, y usarlo acá crearía
# una recursión durante la construcción del propio Configberry. Como
# setup_file_logging() configura el logger raíz, esto igual termina en el
# archivo de log.
#
# Importa que estos mensajes SE VEAN: los errores de escritura del config se
# reportaban con print(), que en Android no va a ningún lado. Un config que no
# se pudo guardar quedaba como una falla silenciosa.
logger = logging.getLogger("fiscalberry.Configberry")
import platformdirs
import platform


appname = 'Fiscalberry'

# Cuánto se espera a que otro proceso termine de escribir el config antes de
# escribir igual. Una escritura lleva milésimas; un plazo así de largo solo se
# agota si el otro proceso quedó congelado en el medio.
PLAZO_DEL_TURNO_SECONDS = 3.0


def _tomar_turno_entre_procesos(ruta, plazo):
    """
    Toma el candado de `ruta`, que comparten todos los procesos que escriben
    el config. Devuelve el archivo abierto (cerrarlo suelta el candado), o
    None si no se pudo tomar en `plazo` segundos.

    El candado es del sistema operativo (`flock`): si el proceso que lo tiene
    muere, se suelta solo. No se lo puede esperar con plazo, así que se lo
    intenta tomar cada pocas milésimas.

    En Windows no hay `flock` y no hace falta: ahí Fiscalberry es un solo
    proceso (ver single_instance), y entre hilos alcanza con los locks.
    """
    try:
        import fcntl
    except ImportError:
        return None

    try:
        archivo = open(ruta, "a+")
    except OSError as e:
        logger.warning(f"No se pudo abrir {ruta}: se escribe el config sin turno ({e})")
        return None
    limite = time.monotonic() + plazo
    while True:
        try:
            fcntl.flock(archivo, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return archivo
        except BlockingIOError:
            if time.monotonic() >= limite:
                archivo.close()
                logger.warning(
                    f"Otro proceso tiene tomado el config hace más de {plazo:g} s: "
                    "se escribe igual.")
                return None
            time.sleep(0.005)
        except OSError as e:
            archivo.close()
            logger.warning(f"No se pudo tomar el turno para escribir el config: {e}")
            return None


class Configberry:
    config = configparser.ConfigParser()
    config.optionxform=str
    _instance = None

    configFilePath = None

    _listeners = []

    # ConfigParser NO es thread-safe, y get()/set() releen y reescriben el mismo
    # objeto desde varios hilos (SIO, consumer MQTT, discover, Clock de la GUI).
    # Hay dos locks, y siempre se toman en este orden:
    #
    # `_rlock` es el turno de escritura dentro de este proceso: lo tiene quien
    # está leyendo el archivo, cambiándolo y volviéndolo a escribir (ver
    # `_turno_de_escritura`). También lo toma desde afuera quien necesita
    # revisar y guardar como una sola operación (printer_setup).
    #
    # `_memoria` protege el parser en memoria. Lo toman los que leen, por un
    # instante, y el que escribe mientras cambia y recarga. Va aparte para que
    # quien espera su turno de escribir (hasta que termine el otro proceso) no
    # frene a los que leen.
    #
    # Reentrantes: una escritura puede llamar a otra, y a las lecturas.
    _rlock = threading.RLock()
    _memoria = threading.RLock()
    _escrituras_anidadas = 0

    # Cache de lectura: evita releer el INI del disco en cada get(). Se relee
    # cuando cambia la firma del archivo (lo escribió este proceso u otro).
    _firma = None
    _loaded = False
    # Hay cambios leídos del disco que todavía no se avisaron a los listeners.
    _cambio_sin_avisar = False

    def _firma_del_archivo(self):
        """
        Identifica una versión del archivo. Con el inodo además de la fecha:
        cada escritura lo reemplaza por un archivo nuevo, y dos escrituras
        seguidas pueden caer en el mismo instante del reloj del sistema de
        archivos.
        """
        try:
            st = os.stat(self.configFilePath)
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size, st.st_ino)

    def _reload_if_changed(self):
        """Relee el INI solo si aun no se cargo o si cambio en disco. Bajo _memoria."""
        firma = self._firma_del_archivo()
        if self._loaded and firma == self._firma:
            return
        antes = self.getJSON()
        self._recargar(firma)
        if self.getJSON() != antes:
            self._cambio_sin_avisar = True

    def _recargar(self, firma=None):
        """
        Deja en memoria exactamente lo que hay en el archivo. Bajo _memoria.

        Se lee con un parser nuevo y se cambia uno por otro: `read()` sobre el
        parser en uso SUMA lo leído a lo que ya había, así que una sección que
        borró el otro proceso (en Android la pantalla y el servicio comparten
        este archivo) seguía en memoria para siempre, y la próxima escritura la
        devolvía al disco. Con el cambio entero, quien lee sin lock ve el
        config anterior o el nuevo, nunca uno a medio cargar.

        Si el archivo no está o no se puede interpretar, queda lo que había.
        """
        nuevo = configparser.ConfigParser()
        nuevo.optionxform = str
        try:
            leido = nuevo.read(self.configFilePath)
        except configparser.Error as e:
            logger.warning(f"El config no se pudo interpretar, se sigue con el anterior: {e}")
            leido = []
        if leido:
            type(self).config = nuevo
        self._loaded = True
        self._firma = firma if firma is not None else self._firma_del_archivo()

    @contextlib.contextmanager
    def _turno_de_escritura(self):
        """
        Leer el archivo, cambiarlo y volver a escribirlo, sin que nadie más lo
        escriba en el medio: ni otro hilo ni otro proceso (en Android la
        pantalla y el servicio escriben el mismo config.ini). Sin esto, lo que
        el otro escribió entre la lectura y la escritura se perdía.

        A los listeners se los llama después de soltar el turno: lo que tarden
        no lo tiene que esperar el otro proceso.
        """
        with self._rlock:
            candado = None
            if self._escrituras_anidadas == 0:
                candado = _tomar_turno_entre_procesos(
                    self.configFilePath + ".lock", PLAZO_DEL_TURNO_SECONDS)
            type(self)._escrituras_anidadas += 1
            try:
                with self._memoria:
                    yield
            finally:
                type(self)._escrituras_anidadas -= 1
                if candado is not None:
                    candado.close()

    def refrescar(self):
        """
        Mira si el archivo cambió y, si cambió su contenido, avisa a los
        listeners. Devuelve True si avisó.

        Es para quien necesita enterarse de lo que escribe OTRO proceso: los
        listeners solo se llaman solos cuando escribe este. Es barato (un
        `stat` cuando no hay cambios), pensado para llamarse cada pocos
        segundos. Nunca lanza.
        """
        try:
            with self._memoria:
                self._reload_if_changed()
                if not self._cambio_sin_avisar:
                    return False
        except Exception as e:
            logger.warning(f"No se pudo revisar si cambió el config: {e}")
            return False
        self.notify_listeners()
        return True


    def __new__(cls):

        if not cls._instance:
            cls._instance = super(Configberry, cls).__new__(cls)
        return cls._instance

    def __init__(self):

        # `_inicializando` corta la reentrada: crear el config importa módulos
        # (device_uuid, el logger) que a su vez piden Configberry(), y esas
        # llamadas anidadas reciben la misma instancia sin volver a entrar acá.
        if getattr(self, 'initialized', False) or getattr(self, '_inicializando', False):
            return

        self._inicializando = True
        try:
            if '_listeners' not in self.__dict__:
                self._listeners = []
            self.configFilePath = self.getConfigFIle()
            self.__create_config_if_not_exists(self.configFilePath)
            # Recién ahora: si crear el config falla, el próximo Configberry()
            # lo vuelve a intentar. Antes `initialized` se marcaba ANTES de
            # crearlo, así que una excepción en el primer arranque (que alguien
            # más arriba se tragaba) dejaba el config.ini vacío por el resto de
            # la vida del proceso, y nada volvía a completarlo.
            self.initialized = True
        finally:
            self._inicializando = False


    def getConfigFIle(self):

        configDirPath = platformdirs.user_config_dir(appname)
        if not os.path.exists(configDirPath):
            os.makedirs(configDirPath)

        CONFIG_FILE_NAME = os.path.join(configDirPath, 'config.ini')

        return CONFIG_FILE_NAME


    def getJSON(self):
        with self._memoria:
            jsondata = {}
            for s in self.sections():
                jsondata.setdefault(s, {})
                for (k, data) in self.config.items(s):
                    jsondata[s].setdefault(k, data)
            return jsondata

    def items(self):
        return self.config.items()

    def sections(self):
        return self.config.sections()

    def findByMac(self, mac):
        "Busca entre todas las sections por la mac"
        for s in self.sections()[1:]:
            if self.config.has_option(s, 'mac'):
                mymac = self.config.get(s, 'mac')
                if mymac == mac:
                    return (s, self.get_config_for_printer(s))
        return False
    
    def validateIniFile(self, filepath):
        '''
        Valida que el archivo de configuracion sea valido
        '''
        try:
            self.config.read(filepath)
            return True
        except Exception as e:
            print(f"Error reading config file: {e}")
            return False
        

    def set(self, section: str, kwargs: dict):
        """
        Guarda `kwargs` en la sección `section` (la crea si no existe). Un
        valor None borra la clave. Devuelve True si quedó guardado (o no había
        nada que cambiar) y False si no se pudo escribir.
        """
        with self._turno_de_escritura():
            guardado, hubo_cambios = self._set_impl(section, kwargs)
        if hubo_cambios:
            self.notify_listeners()
        return guardado

    def _set_impl(self, section: str, kwargs: dict):
        """Devuelve `(guardado, hubo_cambios)`. Dentro del turno de escritura."""
        self._reload_if_changed()
        changes_made = False

        try:
            if not self.config.has_section(section):
                self.config.add_section(section)
                # Si la sección no existía, definitivamente haremos cambios si hay kwargs
                if kwargs:
                    changes_made = True

            for key, value in kwargs.items():
                current_value_str = self.config.get(section, key, fallback=None)

                if value is None:
                    # Si la clave existe, la eliminamos y marcamos que hubo cambios
                    if current_value_str is not None:
                        self.config.remove_option(section, key)
                        changes_made = True
                else:
                    # Convertir el nuevo valor a string para comparación y almacenamiento
                    if isinstance(value, list):
                        new_value_str = ','.join(value)
                    elif isinstance(value, dict):
                        import json
                        new_value_str = json.dumps(value)
                    elif not isinstance(value, str):
                        new_value_str = str(value)
                    else:
                        new_value_str = value

                    # Si el valor es diferente al actual (o si no existía), lo establecemos y marcamos cambio
                    if current_value_str != new_value_str:
                        self.config.set(section, key, new_value_str)
                        changes_made = True

            if changes_made:
                # Sin respaldo: el archivo se reemplaza entero, así que si la
                # escritura falla queda el anterior.
                self._write_atomic()
            return True, changes_made
        except Exception as e:
            logger.error(f"No se pudo guardar el config: {e}")
            return False, False
        finally:
            # Lo que haya quedado en disco es lo que vale: si la escritura
            # falló, lo que se cambió en memoria se descarta.
            if changes_made:
                self._recargar()

    def _write_atomic(self):
        """
        Vuelca el INI a disco de forma atómica: temporal + rename encima.

        `open(path, 'w')` trunca el archivo al instante, así que mientras se
        escribe queda vacío o a medias. En Android eso es una carrera real:
        el proceso de la UI y el del servicio comparten este mismo config.ini.
        Si el otro proceso lee justo en esa ventana, encuentra un config SIN la
        sección SERVIDOR, concluye que está corrupto y lo resetea — y el equipo
        se queda sin uuid (o con otro).

        Sin uuid, la pantalla de vinculación arma `<host>/adopt/` sin
        identificador: el servidor devuelve 500 y el QR queda en blanco. Pasó
        en producción.

        `os.replace()` es atómico en POSIX y en Windows: el que lee ve el
        archivo viejo o el nuevo, nunca uno a medio escribir. Y si el proceso
        muere en el medio, el original queda intacto.
        """
        directorio = os.path.dirname(self.configFilePath) or "."
        fd, tmp_path = tempfile.mkstemp(dir=directorio, prefix=".config-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as configfile:
                self.config.write(configfile)
                configfile.flush()
                os.fsync(configfile.fileno())
            os.replace(tmp_path, self.configFilePath)
        except Exception:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
            raise

    def storeConfig(self):
        """Vuelve a escribir el archivo con lo que hay en memoria."""
        print(f"Reinicializando config file: {self.configFilePath}")
        with self._turno_de_escritura():
            self._reload_if_changed()
            try:
                self._write_atomic()
            except Exception as e:
                logger.error(f"No se pudo escribir el config: {e}")
            self._recargar()
        self.notify_listeners()

    # Claves que [SERVIDOR] necesita para que el cliente funcione, con su valor
    # por defecto. NO incluye uuid: ese es la identidad del equipo y se genera
    # aparte, nunca se pisa.
    SERVIDOR_DEFAULTS = {
        "sio_host": "https://beta.paxapos.com",
        "sio_password": "",
        "verify_ssl": "true",
    }

    def _asegurar_claves_servidor(self):
        """
        Agrega las claves de [SERVIDOR] que falten, sin tocar las que ya están.

        El chequeo de integridad del config solo exigía que existiera `uuid`, de
        modo que un config con uuid pero SIN `sio_host` se consideraba válido
        para siempre y nada volvía a completarlo. Y `sio_host` solo se escribe
        en el reset, que en ese estado ya no se dispara nunca.

        Consecuencia real en un celular: sin `sio_host`, ni el discover ni
        SocketIO salían —el cliente ni siquiera intentaba conectarse— y la
        vinculación moría con ":: Paxaprinter no encontrada", porque el servidor
        jamás se enteró de que el dispositivo existía.

        Solo se completa lo ausente: si alguien apuntó el equipo a otro host,
        ese valor se respeta.
        """
        # Se mira EL ARCHIVO con un parser limpio, no `self.config`.
        #
        # `config` es un atributo de clase, o sea que el ConfigParser se comparte
        # entre todas las instancias, y `read()` FUSIONA: nunca borra claves que
        # ya no estén en el archivo. Un valor viejo en memoria puede entonces
        # tapar una clave que en disco no existe, y la reparación no se haría —
        # dejando el archivo incompleto para el próximo arranque, que es
        # exactamente el problema que esto viene a resolver.
        en_disco = configparser.ConfigParser()
        en_disco.optionxform = str
        try:
            en_disco.read(self.configFilePath)
        except Exception as e:
            logger.error(f"No se pudo releer el config para validarlo: {e}")
            return False

        faltantes = {}
        for clave, valor in self.SERVIDOR_DEFAULTS.items():
            if en_disco.get("SERVIDOR", clave, fallback=None) is None:
                faltantes[clave] = valor

        if not faltantes:
            return False

        logger.warning(
            "Faltaban claves en [SERVIDOR] del config (%s). Se completan con "
            "los valores por defecto; el resto de la configuración no se toca.",
            ", ".join(sorted(faltantes)))
        try:
            self.set("SERVIDOR", faltantes)
        except Exception as e:
            logger.error(f"No se pudieron completar las claves faltantes: {e}")
            return False
        return True

    def asegurar_claves_servidor(self):
        """
        Versión pública de la reparación de [SERVIDOR]: completa las claves que
        falten (sio_host, etc.) sin tocar las que ya están. Devuelve True si
        tuvo que completar algo.

        Para los que se encuentran con un config incompleto en caliente (el
        discover, la pantalla de vinculación) y pueden repararlo en vez de
        fallar.
        """
        return self._asegurar_claves_servidor()

    def resetConfigFile(self):
        # El uuid es la identidad del dispositivo ante Paxapos (y el topic MQTT):
        # si ya hay uno, se conserva. Un reset por config corrupta o por una
        # sección faltante no puede convertir al equipo en otro dispositivo y
        # obligar a re-vincular el comercio.
        from fiscalberry.common.device_uuid import generate_device_uuid

        myUuid = self.config.get("SERVIDOR", "uuid", fallback="") or generate_device_uuid()
        self.set("SERVIDOR", {
            "uuid": myUuid,
            "platform": f"{os.name} {platform.system()} {platform.release()} {platform.machine()}",
            "sio_host": "https://beta.paxapos.com",
            "sio_password": "",
            # Verificación TLS. Poner en false (o definir ca_bundle) para backends con
            # CA privada. Default true para prod.
            "verify_ssl": "true"
            })
        
        self.storeConfig()


    def __create_config_if_not_exists(self, configFile):
        needs_reset = False
        if not os.path.isfile(configFile):
            print(f"NUEVO User config file será creado en {configFile}")
            # Create an empty file first, resetConfigFile will populate it
            try:
                open(configFile, 'w').close()
                needs_reset = True # New file always needs initial config
            except OSError as e:
                logger.error(f"No se pudo crear el config {configFile}: {e}")
                # Handle error appropriately, maybe raise exception or exit
                return 
        else:
            print(f"User Config existente en {configFile}")

        # Always read the config file, even if just created (it will be empty)
        # Con un parser vacío: lo que hubiera en memoria (otro Configberry de
        # este mismo proceso) no es de este archivo.
        type(self).config = configparser.ConfigParser()
        self.config.optionxform = str
        self._loaded = False
        try:
            # Directo sobre el parser en uso: de un archivo dañado se conserva
            # lo que se alcanzó a leer (el uuid, si estaba antes del daño).
            self.config.read(configFile)
        except configparser.Error as e:
             logger.error(f"Config {configFile} ilegible: {e}")
             needs_reset = True # Reset if parsing fails

        # Check for essential section/key only if not already marked for reset
        falta_uuid = False
        if not needs_reset:
            try:
                # Use configparser directly to check existence before get
                if not self.config.has_section("SERVIDOR") or not self.config.has_option("SERVIDOR", "uuid"):
                     print(f"Section SERVIDOR o UUID no encontrado en {configFile}")
                     falta_uuid = True
                else:
                    # Optionally check if uuid value is valid/not empty
                    uuidVal = self.config.get("SERVIDOR", "uuid", fallback=None)
                    if not uuidVal:
                         print(f"Config UUID está vacío en {configFile}")
                         falta_uuid = True
            except configparser.Error as e: # Catch potential errors during check
                 print(f"Error checking config structure: {e}")
                 needs_reset = True

        # Perform reset if needed
        if needs_reset:
            print(f"Reseteando configuración en {configFile}")
            self.resetConfigFile() # This method should handle writing the config
        elif falta_uuid:
            # Solo el uuid, sin resetear: lo que ya está (un sio_host que apunta a
            # otro host, por ejemplo) se respeta, y lo que falte lo completa
            # _asegurar_claves_servidor() más abajo.
            from fiscalberry.common.device_uuid import generate_device_uuid
            self.set("SERVIDOR", {"uuid": generate_device_uuid()})

        self._reload_if_changed()

        # Completar claves faltantes SIN resetear nada de lo que ya hay.
        self._asegurar_claves_servidor()

        # menos el primero que es el de SERVIDOR, mostrar el el resto en consola ya que son las impresoras
        for s in self.sections()[1:]:
            print("Impresora en Config: %s" % s)
            
        self.notify_listeners()
        
          

    def get_config_for_printer(self, printerName):
        '''
        printerName: string
        '''
        
        if isinstance(printerName, dict):
            return printerName
        elif ":" in printerName and "=" not in printerName:
            # if printerName is an IP address, extract IP and PORT.
            # e.g.
            # printerName = "192.168.0.25:9100"
            # host is 192.168.0.25
            # port is 9100
            # e.g. 2
            # printerName = "192.168.0.25"
            # host is 192.168.0.25
            # port is 9100
            # e.g. 3
            # printerName = "192.168.0.25:6100"
            # host is 192.168.0.25
            # port is 6100
            #
            # Se exige que NO haya "=": una config embebida
            # (driver=Bluetooth&mac_address=00:11:22:AA:BB:CC) también trae ":"
            # en la MAC y caía acá, reventando con "too many values to unpack".
            # Eso dejaba sin salida a las impresoras Bluetooth, que son las
            # únicas cuyo parámetro obligatorio contiene ":".
            host, port = printerName.split(":")
            ret = {
                "driver": "Network",
                "host": host,
                "port": port
            }
            return ret
        elif "=" in printerName:
            # if printerName is a string with parameters, extract them.
            # e.g.
            # printerName = "marca=EscP&driver=ReceiptDirectJet&host=192.168.0.25&port=9100"
            # or printerName = "marca=EscP&driver=ReceiptUsb&device=/dev/usb/lp0"
            #
            params = printerName.split('&')
            dictConf = {}
            for param in params:
                key, value = param.split('=')
                dictConf[key] = value
            return dictConf
        elif printerName == "":
            return {}
        elif printerName.count(".") == 3:
            # if printerName is an IP address, use it as the host.
            # e.g.
            # printerName = "192.168.0.25"
            # host is 192.168.0.25
            # port is 9100
            host = printerName
            port = 9100
            ret = {
            "driver": "Network",
            "host": host,
            }
            return ret
        else:
            printerName = printerName
            dictConf = {s: dict(self.config.items(s)) for s in self.config.sections()}
            return dictConf[printerName]

    def get_actual_config(self):
        # Se relee si el archivo cambió: el asistente decide con esto si una
        # impresora ya está configurada, y config.ini también lo escriben el
        # backend (adopción) y, en Android, el otro proceso.
        with self._memoria:
            self._reload_if_changed()
            return {s: dict(self.config.items(s)) for s in self.config.sections()}

    def delete_section(self, section):
        """Borra una sección y guarda. Devuelve True si la borró."""
        with self._turno_de_escritura():
            self._reload_if_changed()

            if section not in self.config.sections():
                logger.debug(f"La sección {section} no existe: no hay nada que borrar.")
                return False

            self.config.remove_section(section)
            try:
                self._write_atomic()
            except Exception as e:
                logger.error(f"No se pudo borrar la sección {section} del config: {e}")
                return False
            finally:
                self._recargar()
        self.notify_listeners()
        return True

    def get(self, section, key, fallback=None):
        with self._memoria:
            self._reload_if_changed()
            return self.config.get(section, key, fallback=fallback)

    def get_ssl_verify(self):
        """
        Resuelve el valor de verificación TLS para requests / socketio.

        Prioridad:
          1) [SERVIDOR] ca_bundle = /ruta/ca.pem  -> verifica contra esa CA propia
             (ideal para backends con CA privada). Aplica a requests.
          2) [SERVIDOR] verify_ssl = false        -> desactiva la verificación
             (solo entornos de desarrollo con CA no instalada).
          3) por defecto True (CAs del sistema/certifi).

        Devuelve str (ruta de bundle) o bool.
        """
        ca = self.get("SERVIDOR", "ca_bundle", fallback="")
        if ca and str(ca).strip():
            return str(ca).strip()
        val = self.get("SERVIDOR", "verify_ssl", fallback="true")
        return str(val).strip().lower() not in ("false", "0", "no", "off")
    
    def is_comercio_adoptado(self):
        """
        Verifica si el comercio ha sido adoptado.
        Un comercio se considera adoptado si tiene configuración de RabbitMQ
        con un tenant asociado en la sección [Paxaprinter].
        
        Retorna True si existe la sección Paxaprinter y tiene un tenant configurado,
        False en caso contrario.
        """
        # Bajo lock para no competir con un set()/delete_section() en curso.
        with self._memoria:
            self._reload_if_changed()
            # Verificar si existe la sección Paxaprinter
            if not self.config.has_section("Paxaprinter"):
                return False

        # Verificar si tiene un tenant configurado
        tenant = self.get("Paxaprinter", "tenant", fallback="")
        
        # El tenant debe existir y no estar vacío ni ser un valor de ejemplo
        if not tenant or tenant.strip() == "":
            return False
        
        # Valores de ejemplo que no se consideran válidos
        example_values = ["your-tenant-name", "tenant-name", "example", "test"]
        if tenant.lower() in example_values:
            return False
        
        return True
    
    def add_listener(self, callback):
        """callback(section: str, values: dict)"""
        self._listeners.append(callback)

    def remove_listener(self, callback):
        self._listeners.remove(callback)

    def notify_listeners(self ):
        self._cambio_sin_avisar = False
        for callback in list(self._listeners):
            try:
                callback(self.getJSON())
            except Exception as e:
                print(f"Error notifying listener: {e}")