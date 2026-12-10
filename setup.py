# setup.py
from setuptools import setup
from Cython.Build import cythonize

from config.configs import APP_AUTHOR, APP_VERSION, PACKAGE_NAME

# setup(
#     name=PACKAGE_NAME,
#     version=APP_VERSION,
#     author=APP_AUTHOR,
#     ext_modules=cythonize("Ruln.py")
# )

setup(
    name=PACKAGE_NAME,
    version=APP_VERSION,
    author=APP_AUTHOR,
    ext_modules=cythonize(
        [
            "libs/KunScan.py",
            "libs/jsonToEn.py",
            "libs/openWrtSetting.py",
            "libs/Ruln.py",
        ]
    ),
)
