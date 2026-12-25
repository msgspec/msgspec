import os
import platform
import sys
import sysconfig

from setuptools import setup
from setuptools.extension import Extension

# Check for 32-bit windows builds, which currently aren't supported. We can't
# rely on `platform.architecture` here since users can still run 32-bit python
# builds on 64 bit architectures.
if sys.platform == "win32" and sys.maxsize == (2**31 - 1):
    import textwrap

    error = """
    ====================================================================
    `msgspec` currently doesn't support 32-bit Python windows builds. If
    this is important for your use case, please comment on this issue:

    https://github.com/msgspec/msgspec/issues/845
    ====================================================================
    """
    print(textwrap.dedent(error))
    exit(1)


def _env_flag(name, default=False):
    val = os.environ.get(name)
    if val is None or not val.strip():
        return default
    return val.strip().lower() not in ("0", "false", "no", "off")


SANITIZE = _env_flag("MSGSPEC_SANITIZE")
COVERAGE = _env_flag("MSGSPEC_COVERAGE")
TSAN = _env_flag("MSGSPEC_TSAN")
DEBUG = _env_flag("MSGSPEC_DEBUG", SANITIZE or TSAN or COVERAGE)

extra_compile_args = []
extra_link_args = []
if TSAN and SANITIZE:
    raise SystemExit("MSGSPEC_TSAN and MSGSPEC_SANITIZE are mutually exclusive")
if SANITIZE:
    extra_compile_args.extend(["-fsanitize=address", "-fsanitize=undefined"])
    extra_link_args.extend(["-lasan", "-lubsan"])
if COVERAGE:
    extra_compile_args.append("--coverage")
    extra_link_args.append("-lgcov")
if TSAN:
    extra_compile_args.extend(["-fsanitize=thread", "-fno-omit-frame-pointer"])
    extra_link_args.append("-fsanitize=thread")
if DEBUG:
    extra_compile_args.extend(["-O0", "-g", "-UNDEBUG"])
elif sys.platform != "win32":
    extra_compile_args.extend(["-g0"])
    if sys.platform == "darwin" and platform.machine().lower() == "arm64":
        extra_compile_args.extend(["-flto=thin"])
        extra_link_args.extend(["-flto=thin"])

# from https://py-free-threading.github.io/faq/#im-trying-to-build-a-library-on-windows-but-msvc-says-c-atomic-support-is-not-enabled
# MSVC needs explicit flags to enable C11 atomics support; MinGW GCC
# provides them by default and rejects the MSVC-style "/std:..." flags.
# Only pass them when the configured compiler is MSVC.
cc = sysconfig.get_config_var("CC") or ""
if sys.platform == "win32" and "gcc" not in cc and "clang" not in cc:
    extra_compile_args.extend(
        [
            "/std:c11",
            "/experimental:c11atomics",
        ]
    )

libraries = []
if sys.platform != "win32":
    libraries.append("m")

ext_modules = [
    Extension(
        "msgspec._core",
        [os.path.join("src", "msgspec", "_core.c")],
        libraries=libraries,
        extra_compile_args=extra_compile_args,
        extra_link_args=extra_link_args,
    )
]

setup(
    ext_modules=ext_modules,
)
