# coding=utf-8
"""
Doble de pyjnius que busca las clases como lo hace Android.

pyjnius resuelve una clase con `FindClass`. En Android, el resultado depende
del hilo:

- En el hilo principal de la app (el de Kivy, que es un hilo de Java) se usa
  el cargador de clases de la app: aparecen todas.
- En un hilo creado por Python (enganchado con AttachCurrentThread) se usa el
  cargador del sistema, que solo conoce las clases de Android. Las propias del
  APK (PythonActivity, el servicio que genera python-for-android, las de
  pyjnius) no aparecen, y la búsqueda falla con ClassNotFoundException.

pyjnius recuerda cada clase que resolvió con `autoclass`: una clase del APK
resuelta una vez en el hilo principal se puede usar después desde cualquier
hilo. `find_javaclass` y los proxies (`PythonJavaClass`) no usan ese recuerdo.

Con este doble, el código que le habla a Android desde otro hilo falla en los
tests igual que en un equipo real.
"""

import sys
import threading
import types

DEL_SISTEMA = ("android.", "java.", "javax.", "dalvik.")


class JavaException(Exception):
    pass


class Jnius:
    """
    `clases` es lo que existe en el equipo: nombre de la clase -> el objeto
    que devuelve `autoclass`. Lo que no está ahí no existe para nadie.
    """

    def __init__(self, clases):
        self.clases = dict(clases)
        self.resueltas = {}
        # (clase, hilo) de cada búsqueda que llegó a Android.
        self.busquedas = []
        # (interfaces, hilo) de cada proxy creado.
        self.proxies = []

    def _buscar(self, nombre):
        nombre = nombre.replace("/", ".")
        hilo = threading.current_thread()
        self.busquedas.append((nombre, hilo))
        del_apk = not nombre.startswith(DEL_SISTEMA)
        if nombre not in self.clases or (del_apk and hilo is not threading.main_thread()):
            raise JavaException(
                f'JVM exception occurred: Didn\'t find class "{nombre}" on path: '
                'DexPathList[[directory "."],nativeLibraryDirectories=[/system/lib64]] '
                "java.lang.ClassNotFoundException")
        return self.clases[nombre]

    def autoclass(self, nombre):
        if nombre not in self.resueltas:
            self.resueltas[nombre] = self._buscar(nombre)
        return self.resueltas[nombre]

    def find_javaclass(self, nombre):
        return self._buscar(nombre)

    def buscadas_fuera_del_hilo_principal(self):
        return [nombre for nombre, hilo in self.busquedas
                if hilo is not threading.main_thread() and not nombre.startswith(DEL_SISTEMA)]

    def como_modulo(self):
        jnius = self

        class PythonJavaClass:
            """Al construirse arma el proxy de Java, como `create_proxy_instance`."""

            __javainterfaces__ = []

            def __init__(self, *args, **kwargs):
                jnius.autoclass("java.lang.reflect.Proxy")
                jnius.autoclass("org.jnius.NativeInvocationHandler")
                for interfaz in self.__javainterfaces__:
                    jnius.find_javaclass(interfaz)
                jnius.proxies.append((list(self.__javainterfaces__),
                                      threading.current_thread()))

        modulo = types.ModuleType("jnius")
        modulo.autoclass = self.autoclass
        modulo.find_javaclass = self.find_javaclass
        modulo.PythonJavaClass = PythonJavaClass
        modulo.JavaException = JavaException
        modulo.java_method = lambda firma, name=None: (lambda funcion: funcion)
        return modulo

    def instalar(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "jnius", self.como_modulo())
        return self
