"""Dependency-to-system-package mapping: the core data structure that prevents first-build failures.

This module maps language-level package names to the apt packages required to build/run
them on Debian/Ubuntu (the dominant Docker base). It is the single highest-impact data
file in Bondo -- every first-build failure it prevents is a Docker rebuild cycle saved.

Design decisions:
  - Python module (not JSON/TOML) because we need version-conditional logic, helper
    functions, and inline comments explaining WHY each mapping exists.
  - All apt package names target Debian Bookworm / Ubuntu 22.04+ (the current default
    base images in step4_dockerize).
  - Each language has two data structures:
      LANG_PACKAGE_DEPS: dict mapping package_name -> List[str] of apt packages
      LANG_ALWAYS_DEPS:  List[str] of apt packages every project in that language needs
  - Package names are normalized to lowercase with hyphens converted to underscores
    (matching pip's normalization) for Python. Other languages use their native casing.
  - Empty list [] means "this package is known and needs NO system deps" (e.g.,
    psycopg2-binary). This is distinct from a package not being in the dict at all
    (unknown -- might need deps, might not).

Maintenance:
  - When Bondo encounters a build failure caused by a missing system dep, the LLM
    patch loop in step4_dockerize fixes it. Those fixes should be backported here
    so future runs don't need the LLM cycle.
  - Run `bondo update-deps` (planned) to auto-discover new mappings from recent
    build logs.
  - Community contributions: PR with the package name, the apt deps, and a link to
    the upstream build docs or the error message that revealed the dep.

Usage:
  from repo_hunter.data.system_deps import lookup_system_deps

  # Returns ["libpq-dev", "gcc"] for psycopg2, [] for psycopg2-binary, None for unknown
  deps = lookup_system_deps("python", "psycopg2")

  # Returns base deps every Python project should have
  base = get_always_deps("python")
"""

from __future__ import annotations


# =============================================================================
# 1. PYTHON (pip packages -> apt packages)
# =============================================================================
# Focus: packages with C extensions, system library bindings, or FFI calls.
# Pure-Python packages (requests, flask, django) are intentionally absent.

PYTHON_PACKAGE_DEPS: Dict[str, List[str]] = {
    # -- Database drivers --
    "psycopg2":             ["libpq-dev", "gcc"],
    "psycopg2_binary":      [],  # ships its own libpq
    "psycopg":              ["libpq-dev", "gcc"],  # psycopg3 with C extension
    "asyncpg":              ["gcc", "python3-dev"],
    "mysqlclient":          ["libmysqlclient-dev", "gcc", "pkg-config"],
    "pymssql":              ["freetds-dev", "gcc"],
    "cx_oracle":            [],  # needs Oracle client, not apt-installable
    "oracledb":             [],  # pure Python mode available

    # -- Scientific / numeric --
    "numpy":                ["gcc", "python3-dev"],
    "scipy":                ["gcc", "gfortran", "python3-dev", "libopenblas-dev"],
    "pandas":               ["gcc", "python3-dev"],
    "scikit_learn":         ["gcc", "gfortran", "python3-dev"],
    "scikit_image":         ["gcc", "python3-dev"],
    "matplotlib":           ["gcc", "python3-dev", "libfreetype6-dev", "pkg-config"],
    "statsmodels":          ["gcc", "python3-dev"],
    "xgboost":              ["gcc", "python3-dev", "cmake"],
    "lightgbm":             ["gcc", "python3-dev", "cmake", "libgomp1"],
    "catboost":             [],  # ships prebuilt wheels
    "pyarrow":              ["gcc", "python3-dev", "cmake"],
    "tables":               ["libhdf5-dev", "gcc", "python3-dev", "pkg-config"],
    "h5py":                 ["libhdf5-dev", "gcc", "python3-dev", "pkg-config"],
    "netcdf4":              ["libnetcdf-dev", "libhdf5-dev", "gcc", "python3-dev"],
    "shapely":              ["libgeos-dev", "gcc"],
    "fiona":                ["libgdal-dev", "gcc", "python3-dev"],
    "geopandas":            ["libgdal-dev", "libgeos-dev", "libproj-dev", "gcc"],
    "rasterio":             ["libgdal-dev", "gcc", "python3-dev"],
    "cartopy":              ["libgeos-dev", "libproj-dev", "gcc", "python3-dev"],

    # -- Image / media processing --
    "pillow":               ["libjpeg-dev", "zlib1g-dev", "libtiff-dev", "libfreetype6-dev",
                             "liblcms2-dev", "libwebp-dev"],
    "opencv_python":        ["libgl1-mesa-glx", "libglib2.0-0"],
    "opencv_python_headless": ["libglib2.0-0"],
    "opencv_contrib_python": ["libgl1-mesa-glx", "libglib2.0-0"],
    "imagecodecs":          ["gcc", "python3-dev", "liblzma-dev", "libblosc-dev",
                             "libbz2-dev", "libzstd-dev", "libjpeg-dev", "zlib1g-dev"],
    "av":                   ["libavformat-dev", "libavcodec-dev", "libavutil-dev",
                             "libswscale-dev", "libswresample-dev", "gcc", "pkg-config"],
    "pydub":                ["ffmpeg"],
    "soundfile":            ["libsndfile1-dev"],
    "librosa":              ["libsndfile1-dev", "ffmpeg"],

    # -- Cryptography / security --
    "cryptography":         ["libffi-dev", "libssl-dev", "cargo", "pkg-config"],
    "pynacl":               ["libsodium-dev", "gcc"],
    "bcrypt":               ["gcc", "python3-dev"],
    "argon2_cffi":          ["gcc", "python3-dev"],
    "paramiko":             [],  # depends on cryptography but no extra system deps
    "pyopenssl":            [],  # depends on cryptography

    # -- XML / HTML parsing --
    "lxml":                 ["libxml2-dev", "libxslt1-dev", "gcc"],
    "xmlsec":               ["libxml2-dev", "libxmlsec1-dev", "libxmlsec1-openssl", "gcc", "pkg-config"],

    # -- Serialization / config --
    "pyyaml":               ["libyaml-dev"],
    "ujson":                ["gcc", "python3-dev"],
    "orjson":               ["cargo"],  # written in Rust
    "msgpack":              ["gcc", "python3-dev"],
    "protobuf":             ["gcc", "python3-dev"],
    "thrift":               ["gcc", "python3-dev"],
    "avro_python3":         [],

    # -- Networking / async --
    "grpcio":               ["gcc", "python3-dev"],
    "grpcio_tools":         ["gcc", "python3-dev"],
    "uvloop":               ["gcc", "python3-dev"],
    "gevent":               ["gcc", "python3-dev", "libevent-dev"],
    "greenlet":             ["gcc", "python3-dev"],
    "twisted":              [],  # pure Python core, optional C extensions
    "pyzmq":                ["libzmq3-dev", "gcc", "python3-dev"],
    "pycurl":               ["libcurl4-openssl-dev", "libssl-dev", "gcc"],

    # -- Build backends (pyproject.toml [build-system] requires) --
    "meson_python":         ["meson", "ninja-build", "pkg-config"],
    "mesonpy":              ["meson", "ninja-build", "pkg-config"],
    "scikit_build":         ["cmake", "ninja-build"],
    "scikit_build_core":    ["cmake", "ninja-build"],
    "maturin":              ["cargo", "rustc"],

    # -- FFI / system bindings --
    "cffi":                 ["libffi-dev", "gcc"],
    "cython":               ["gcc", "python3-dev"],
    "pybind11":             ["gcc", "python3-dev", "cmake"],
    "swig":                 ["swig", "gcc"],
    "ctypesgen":            [],

    # -- ML / AI frameworks --
    "torch":                [],  # ships prebuilt wheels (CPU/CUDA)
    "tensorflow":           [],  # ships prebuilt wheels
    "jax":                  [],  # ships prebuilt wheels
    "onnxruntime":          [],
    "tokenizers":           ["cargo"],  # Rust extension
    "sentencepiece":        ["gcc", "python3-dev", "cmake"],
    "faiss_cpu":            ["gcc", "python3-dev"],
    "chromadb":             ["gcc", "python3-dev"],

    # -- Web / GUI --
    "uvicorn":              [],  # but uvloop dep needs system deps
    "gunicorn":             [],
    "daphne":               [],
    "weasyprint":           ["libpango-1.0-0", "libpangocairo-1.0-0", "libgdk-pixbuf2.0-0",
                             "libffi-dev", "shared-mime-info"],
    "cairocffi":            ["libcairo2-dev", "libffi-dev", "gcc", "pkg-config"],
    "cairosvg":             ["libcairo2-dev", "libffi-dev"],
    "pygobject":            ["libgirepository1.0-dev", "gcc", "python3-dev", "libcairo2-dev",
                             "pkg-config", "gir1.2-gtk-3.0"],
    "wxpython":             ["libwxgtk3.2-dev", "gcc", "python3-dev"],
    "pyqt5":                [],  # ships prebuilt wheels
    "pyside6":              [],

    # -- Compression --
    "lz4":                  ["liblz4-dev", "gcc", "python3-dev"],
    "zstandard":            [],  # bundles libzstd source
    "python_snappy":        ["libsnappy-dev", "gcc", "python3-dev"],
    "brotli":               ["gcc", "python3-dev"],
    "blosc2":               ["gcc", "python3-dev", "cmake"],

    # -- System / process --
    "psutil":               ["gcc", "python3-dev"],
    "setproctitle":         ["gcc", "python3-dev"],
    "python_prctl":         ["libcap-dev", "gcc"],

    # -- Misc popular --
    "regex":                ["gcc", "python3-dev"],
    "markupsafe":           ["gcc", "python3-dev"],
    "multidict":            ["gcc", "python3-dev"],
    "yarl":                 ["gcc", "python3-dev"],
    "aiohttp":              ["gcc", "python3-dev"],
    "frozenlist":           ["gcc", "python3-dev"],
    "charset_normalizer":   ["gcc", "python3-dev"],  # optional C accelerator
    "wrapt":                ["gcc", "python3-dev"],
    "rapidfuzz":            ["gcc", "python3-dev"],
    "editdistance":         ["gcc", "python3-dev"],
    "dulwich":              ["gcc", "python3-dev"],
    "pygit2":               ["libgit2-dev", "gcc", "python3-dev", "pkg-config"],
    "ruamel.yaml.clib":     ["gcc", "python3-dev"],
    "netifaces":            ["gcc", "python3-dev"],
    "zope.interface":       ["gcc", "python3-dev"],
}

PYTHON_ALWAYS_DEPS: List[str] = [
    # Pip itself needs these for building any wheel with C extensions.
    # The python:*-slim images do NOT include them.
    "gcc",
    "python3-dev",
]


# =============================================================================
# 2. NODE.JS (npm packages -> apt packages)
# =============================================================================
# Focus: native addons that use node-gyp or N-API and link against system libs.
# Pure-JS packages are intentionally absent.

NODE_PACKAGE_DEPS: Dict[str, List[str]] = {
    # -- Build toolchain (needed by ANY native addon) --
    "node_gyp":             ["build-essential", "python3"],
    "nan":                  ["build-essential", "python3"],
    "node_addon_api":       ["build-essential", "python3"],
    "napi_macros":          ["build-essential", "python3"],

    # -- Image processing --
    "sharp":                ["libvips-dev", "build-essential"],
    "canvas":               ["libcairo2-dev", "libjpeg-dev", "libpango1.0-dev", "libgif-dev",
                             "build-essential", "g++", "python3"],
    "jimp":                 [],  # pure JS
    "puppeteer":            ["libnss3", "libatk1.0-0", "libatk-bridge2.0-0", "libcups2",
                             "libxcomposite1", "libxdamage1", "libxrandr2", "libgbm1",
                             "libpango-1.0-0", "libcairo2", "libasound2", "libxshmfence1"],

    # -- Database drivers --
    "pg_native":            ["libpq-dev", "build-essential"],
    "better_sqlite3":       ["build-essential", "python3"],
    "sqlite3":              ["build-essential", "python3"],
    "realm":                ["build-essential", "python3"],
    "odbc":                 ["unixodbc-dev", "build-essential"],
    "ibm_db":               ["build-essential", "python3"],

    # -- Cryptography --
    "bcrypt":               ["build-essential", "python3"],
    "argon2":               ["build-essential", "python3"],
    "sodium_native":        ["libsodium-dev", "build-essential"],

    # -- Compression --
    "snappy":               ["libsnappy-dev", "build-essential"],
    "lz4":                  ["liblz4-dev", "build-essential"],
    "zstd_codec":           ["libzstd-dev", "build-essential"],
    "brotli":               ["build-essential", "python3"],

    # -- System / OS --
    "fsevents":             [],  # macOS only, no-op on Linux
    "unix_dgram":           ["build-essential", "python3"],
    "dbus_native":          ["libdbus-1-dev", "build-essential"],
    "uws":                  ["build-essential"],
    "bufferutil":           ["build-essential", "python3"],
    "utf_8_validate":       ["build-essential", "python3"],

    # -- Networking --
    "zeromq":               ["libzmq3-dev", "build-essential"],
    "grpc":                 ["build-essential", "python3"],
    "@grpc/grpc_js":        [],  # pure JS

    # -- Misc --
    "re2":                  ["build-essential", "python3"],  # Google RE2 bindings
    "cpu_features":         ["build-essential", "python3"],
    "farmhash":             ["build-essential", "python3"],
    "xxhash":               ["build-essential", "python3"],
    "microtime":            ["build-essential", "python3"],
    "dtrace_provider":      ["build-essential", "python3"],
    "node_expat":           ["libexpat1-dev", "build-essential"],
    "libxmljs":             ["libxml2-dev", "build-essential"],
    "libxmljs2":            ["libxml2-dev", "build-essential"],
    "node_sass":            ["build-essential", "python3"],  # deprecated but still in the wild
    "sass":                 [],  # dart-sass, pure JS
    "esbuild":              [],  # ships prebuilt binaries
    "swc":                  [],  # ships prebuilt binaries
    "keytar":               ["libsecret-1-dev", "build-essential"],
    "robotjs":              ["libxtst-dev", "libpng-dev", "build-essential"],
    "ffi_napi":             ["libffi-dev", "build-essential"],
    "ref_napi":             ["build-essential", "python3"],
    "node_rdkafka":         ["librdkafka-dev", "build-essential"],
    "node_hid":             ["libudev-dev", "build-essential"],
    "usb":                  ["libusb-1.0-0-dev", "libudev-dev", "build-essential"],
    "serialport":           ["libudev-dev", "build-essential"],
}

NODE_ALWAYS_DEPS: List[str] = [
    # node:*-slim images include node + npm but not build tools.
    # Any project with native addons needs these.
    "build-essential",
    "python3",  # node-gyp requires python
]


# =============================================================================
# 3. RUBY (gems -> apt packages)
# =============================================================================
# Focus: gems with native C extensions.

RUBY_PACKAGE_DEPS: Dict[str, List[str]] = {
    # -- Database --
    "pg":                   ["libpq-dev", "build-essential"],
    "mysql2":               ["libmysqlclient-dev", "build-essential"],
    "sqlite3":              ["libsqlite3-dev", "build-essential"],
    "trilogy":              ["build-essential"],  # MySQL driver, bundles its own client

    # -- Parsing / XML --
    "nokogiri":             ["libxml2-dev", "libxslt1-dev", "build-essential", "pkg-config"],
    "oj":                   ["build-essential"],
    "ox":                   ["build-essential"],
    "msgpack":              ["build-essential"],

    # -- Image --
    "mini_magick":          ["imagemagick"],
    "rmagick":              ["libmagickwand-dev", "build-essential", "pkg-config"],
    "vips":                 ["libvips-dev", "build-essential"],
    "ruby_vips":            ["libvips-dev", "build-essential"],

    # -- Crypto --
    "bcrypt":               ["build-essential"],
    "rbnacl":               ["libsodium-dev"],

    # -- HTTP / Networking --
    "curb":                 ["libcurl4-openssl-dev", "build-essential"],
    "eventmachine":         ["build-essential"],
    "ffi":                  ["libffi-dev", "build-essential"],
    "grpc":                 ["build-essential"],
    "http_parser.rb":       ["build-essential"],

    # -- System --
    "nio4r":                ["build-essential"],
    "puma":                 ["build-essential"],
    "unicorn":              ["build-essential"],
    "posix_spawn":          ["build-essential"],
    "rb_inotify":           [],  # pure Ruby

    # -- Compression --
    "snappy":               ["libsnappy-dev", "build-essential"],
    "zstd_ruby":            ["libzstd-dev", "build-essential"],
    "brotli":               ["build-essential"],

    # -- Misc --
    "sassc":                ["build-essential"],
    "libv8":                ["build-essential"],
    "mini_racer":           ["build-essential"],
    "therubyracer":         ["libv8-dev", "build-essential"],
    "redcarpet":            ["build-essential"],
    "racc":                 ["build-essential"],
    "unf_ext":              ["build-essential"],
    "byebug":               ["build-essential"],
    "json":                 ["build-essential"],
    "date":                 ["build-essential"],
    "io_console":           ["build-essential"],
    "strscan":              ["build-essential"],
    "charlock_holmes":      ["libicu-dev", "build-essential"],
    "rugged":               ["libgit2-dev", "cmake", "build-essential", "pkg-config"],
    "re2":                  ["libre2-dev", "build-essential"],
    "presto_parser":        ["build-essential"],
}

RUBY_ALWAYS_DEPS: List[str] = [
    "build-essential",
    "libffi-dev",
    "git",  # Bundler fetches gems from git repos
]


# =============================================================================
# 4. PHP (composer ext-* requirements -> apt + docker-php-ext-install)
# =============================================================================
# PHP in Docker is special: system libs install via apt, then extensions are compiled
# via docker-php-ext-install or pecl. We provide both the apt deps AND the ext name.

PHP_EXTENSION_DEPS: Dict[str, dict] = {
    # format: ext_name -> {"apt": [...], "install_cmd": "docker-php-ext-install <ext>"}
    # or {"apt": [...], "install_cmd": "pecl install <ext> && docker-php-ext-enable <ext>"}
    "gd":           {"apt": ["libpng-dev", "libjpeg-dev", "libfreetype6-dev", "libwebp-dev"],
                     "configure": "docker-php-ext-configure gd --with-freetype --with-jpeg --with-webp",
                     "install_cmd": "docker-php-ext-install gd"},
    "intl":         {"apt": ["libicu-dev"],
                     "install_cmd": "docker-php-ext-install intl"},
    "zip":          {"apt": ["libzip-dev", "unzip"],
                     "install_cmd": "docker-php-ext-install zip"},
    "pdo_mysql":    {"apt": [],
                     "install_cmd": "docker-php-ext-install pdo_mysql"},
    "pdo_pgsql":    {"apt": ["libpq-dev"],
                     "install_cmd": "docker-php-ext-install pdo_pgsql"},
    "pgsql":        {"apt": ["libpq-dev"],
                     "install_cmd": "docker-php-ext-install pgsql"},
    "mysqli":       {"apt": [],
                     "install_cmd": "docker-php-ext-install mysqli"},
    "soap":         {"apt": ["libxml2-dev"],
                     "install_cmd": "docker-php-ext-install soap"},
    "xsl":          {"apt": ["libxslt1-dev", "libxml2-dev"],
                     "install_cmd": "docker-php-ext-install xsl"},
    "bcmath":       {"apt": [],
                     "install_cmd": "docker-php-ext-install bcmath"},
    "opcache":      {"apt": [],
                     "install_cmd": "docker-php-ext-install opcache"},
    "pcntl":        {"apt": [],
                     "install_cmd": "docker-php-ext-install pcntl"},
    "sockets":      {"apt": [],
                     "install_cmd": "docker-php-ext-install sockets"},
    "exif":         {"apt": [],
                     "install_cmd": "docker-php-ext-install exif"},
    "calendar":     {"apt": [],
                     "install_cmd": "docker-php-ext-install calendar"},
    "gettext":      {"apt": [],
                     "install_cmd": "docker-php-ext-install gettext"},
    "imap":         {"apt": ["libc-client-dev", "libkrb5-dev"],
                     "configure": "docker-php-ext-configure imap --with-kerberos --with-imap-ssl",
                     "install_cmd": "docker-php-ext-install imap"},
    "ldap":         {"apt": ["libldap2-dev"],
                     "install_cmd": "docker-php-ext-install ldap"},
    "imagick":      {"apt": ["libmagickwand-dev"],
                     "install_cmd": "pecl install imagick && docker-php-ext-enable imagick"},
    "redis":        {"apt": [],
                     "install_cmd": "pecl install redis && docker-php-ext-enable redis"},
    "memcached":    {"apt": ["libmemcached-dev", "zlib1g-dev"],
                     "install_cmd": "pecl install memcached && docker-php-ext-enable memcached"},
    "apcu":         {"apt": [],
                     "install_cmd": "pecl install apcu && docker-php-ext-enable apcu"},
    "mongodb":      {"apt": ["libssl-dev"],
                     "install_cmd": "pecl install mongodb && docker-php-ext-enable mongodb"},
    "xdebug":       {"apt": [],
                     "install_cmd": "pecl install xdebug && docker-php-ext-enable xdebug"},
    "swoole":       {"apt": ["libssl-dev", "libcurl4-openssl-dev"],
                     "install_cmd": "pecl install swoole && docker-php-ext-enable swoole"},
    "grpc":         {"apt": ["zlib1g-dev"],
                     "install_cmd": "pecl install grpc && docker-php-ext-enable grpc"},
    "protobuf":     {"apt": [],
                     "install_cmd": "pecl install protobuf && docker-php-ext-enable protobuf"},
    "ev":           {"apt": ["libev-dev"],
                     "install_cmd": "pecl install ev && docker-php-ext-enable ev"},
    "event":        {"apt": ["libevent-dev", "libssl-dev"],
                     "install_cmd": "pecl install event && docker-php-ext-enable event"},
    "ssh2":         {"apt": ["libssh2-1-dev"],
                     "install_cmd": "pecl install ssh2 && docker-php-ext-enable ssh2"},
    "yaml":         {"apt": ["libyaml-dev"],
                     "install_cmd": "pecl install yaml && docker-php-ext-enable yaml"},
}

PHP_ALWAYS_DEPS: List[str] = [
    "unzip",   # composer needs it
    "git",     # composer fetches from git
    "curl",    # composer installer
    "libzip-dev",  # very commonly needed
]


# =============================================================================
# 5. RUST (cargo crates -> apt packages)
# =============================================================================
# Focus: -sys crates that bind to C libraries via pkg-config or cmake.

RUST_PACKAGE_DEPS: Dict[str, List[str]] = {
    # -- TLS / Crypto --
    "openssl_sys":          ["libssl-dev", "pkg-config"],
    "openssl":              ["libssl-dev", "pkg-config"],
    "native_tls":           ["libssl-dev", "pkg-config"],
    "rustls":               [],  # pure Rust TLS
    "ring":                 ["gcc"],  # bundles its own crypto, needs C compiler for asm

    # -- Database --
    "libpq_sys":            ["libpq-dev", "pkg-config"],
    "pq_sys":               ["libpq-dev", "pkg-config"],
    "diesel":               [],  # depends on the feature: postgres->libpq, mysql->libmysqlclient, sqlite->libsqlite3
    "libsqlite3_sys":       ["libsqlite3-dev", "pkg-config"],
    "rusqlite":             ["libsqlite3-dev", "pkg-config"],
    "mysql_sys":            ["libmysqlclient-dev", "pkg-config"],
    "rocksdb_sys":          ["librocksdb-dev", "libclang-dev", "clang", "pkg-config"],
    "lmdb_sys":             ["liblmdb-dev", "pkg-config"],

    # -- Compression --
    "zstd_sys":             ["libzstd-dev", "pkg-config"],
    "lz4_sys":              ["liblz4-dev", "pkg-config"],
    "bzip2_sys":            ["libbz2-dev"],
    "libz_sys":             ["zlib1g-dev"],
    "snappy_sys":           ["libsnappy-dev", "pkg-config"],
    "brotli_sys":           [],  # bundles source
    "flate2":               [],  # uses miniz_oxide (pure Rust) by default

    # -- Image / Graphics --
    "image":                [],  # pure Rust
    "png_sys":              ["libpng-dev", "pkg-config"],
    "jpeg_sys":             ["libjpeg-dev", "pkg-config"],
    "freetype_sys":         ["libfreetype6-dev", "pkg-config"],
    "cairo_sys":            ["libcairo2-dev", "pkg-config"],
    "pango_sys":            ["libpango1.0-dev", "pkg-config"],
    "glib_sys":             ["libglib2.0-dev", "pkg-config"],
    "gdk_pixbuf_sys":       ["libgdk-pixbuf2.0-dev", "pkg-config"],
    "gtk_sys":              ["libgtk-3-dev", "pkg-config"],

    # -- Audio / Video --
    "alsa_sys":             ["libasound2-dev", "pkg-config"],
    "libpulse_sys":         ["libpulse-dev", "pkg-config"],
    "ffmpeg_sys":           ["libavformat-dev", "libavcodec-dev", "libavutil-dev",
                             "libswscale-dev", "libswresample-dev", "pkg-config", "clang"],

    # -- System --
    "libdbus_sys":          ["libdbus-1-dev", "pkg-config"],
    "libudev_sys":          ["libudev-dev", "pkg-config"],
    "libusb1_sys":          ["libusb-1.0-0-dev", "pkg-config"],
    "curl_sys":             ["libcurl4-openssl-dev", "pkg-config"],
    "git2":                 ["libgit2-dev", "libssl-dev", "pkg-config"],
    "libgit2_sys":          ["libgit2-dev", "libssl-dev", "pkg-config"],
    "zmq_sys":              ["libzmq3-dev", "pkg-config"],
    "rdkafka_sys":          ["librdkafka-dev", "pkg-config"],

    # -- Parsing / Data --
    "libxml2_sys":          ["libxml2-dev", "pkg-config"],
    "onig_sys":             ["libonig-dev", "pkg-config"],  # Oniguruma regex
    "pcre2_sys":            ["libpcre2-dev", "pkg-config"],
    "yaml_rust":            [],  # pure Rust
    "serde":                [],  # pure Rust
    "serde_json":           [],

    # -- Build tools --
    "cmake":                ["cmake"],  # cmake crate needs cmake binary
    "cc":                   ["gcc"],    # cc crate compiles C/C++ code
    "bindgen":              ["libclang-dev", "clang"],
    "pkg_config":           ["pkg-config"],
}

RUST_ALWAYS_DEPS: List[str] = [
    "gcc",
    "pkg-config",
    "libssl-dev",  # vast majority of Rust projects use TLS
]


# =============================================================================
# 6. GO (go modules -> apt packages)
# =============================================================================
# Focus: CGO-enabled packages that link against C libraries.
# Pure-Go packages (the majority) need nothing.

GO_PACKAGE_DEPS: Dict[str, List[str]] = {
    # CGO database drivers
    "go_sqlite3":           ["gcc", "libsqlite3-dev"],     # mattn/go-sqlite3
    "sqlite3":              ["gcc", "libsqlite3-dev"],
    "pq":                   [],  # lib/pq is pure Go
    "pgx":                  [],  # jackc/pgx is pure Go

    # CGO crypto/security
    "pkcs11":               ["gcc", "libltdl-dev"],
    "openssl":              ["gcc", "libssl-dev", "pkg-config"],

    # Image / Graphics
    "imaging":              [],  # pure Go (disintegration/imaging)
    "gg":                   ["gcc", "libfreetype6-dev"],  # fogleman/gg
    "go_cairo":             ["gcc", "libcairo2-dev", "pkg-config"],

    # System
    "go_libvirt":           ["gcc", "libvirt-dev", "pkg-config"],
    "pcap":                 ["gcc", "libpcap-dev"],
    "gopacket":             ["gcc", "libpcap-dev"],
    "go_fuse":              ["gcc", "libfuse-dev"],
    "go_alsa":              ["gcc", "libasound2-dev"],
    "portaudio":            ["gcc", "portaudio19-dev"],
    "termbox_go":           [],  # pure Go

    # Compression
    "zstd":                 ["gcc", "libzstd-dev"],  # some zstd bindings use CGO
    "snappy":               ["gcc"],  # golang/snappy uses CGO optionally

    # Data / ML
    "go_python3":           ["gcc", "python3-dev"],
    "gonum":                [],  # pure Go
    "gorgonia":             ["gcc"],

    # gRPC & protobuf
    "grpc_go":              [],  # pure Go
    "protobuf":             [],  # pure Go (google.golang.org/protobuf)
    "proto":                [],  # deprecated github.com/golang/protobuf

    # Git
    "go_git":               [],  # pure Go (go-git/go-git)
    "git2go":               ["gcc", "libgit2-dev", "cmake", "pkg-config"],

    # Misc
    "rocksdb":              ["gcc", "librocksdb-dev"],
    "leveldb":              ["gcc", "libleveldb-dev", "libsnappy-dev"],
    "rdkafka":              ["gcc", "librdkafka-dev", "pkg-config"],
    "zmq4":                 ["gcc", "libzmq3-dev", "pkg-config"],
}

GO_ALWAYS_DEPS: List[str] = [
    "gcc",  # for CGO (enabled by default in go build)
    "git",  # go mod download fetches from git
]


# =============================================================================
# 7. JAVA / KOTLIN (gradle/maven -> apt or system tools)
# =============================================================================
# Java itself ships in the base image (eclipse-temurin). The mappings below
# cover plugins and native JNI dependencies.

JAVA_PACKAGE_DEPS: Dict[str, List[str]] = {
    # -- JNI / native libraries --
    "sqlite_jdbc":          [],  # bundles native lib in jar
    "rocksdbjni":           [],  # bundles native lib
    "leveldbjni":           ["libleveldb-dev", "libsnappy-dev"],
    "netty_tcnative":       ["libssl-dev", "libapr1-dev"],
    "netty_transport_native_epoll": [],  # bundles source, builds at compile time
    "conscrypt":            [],  # bundles BoringSSL
    "snappy_java":          [],  # bundles native lib
    "lz4_java":             [],  # bundles native lib
    "zstd_jni":             [],  # bundles native lib
    "javacv":               ["libopencv-dev"],  # depends on OpenCV JNI
    "javacpp":              ["gcc"],
    "jna":                  [],  # pure Java FFI
    "jnr_ffi":              [],  # pure Java FFI
    "grpc_netty":           [],

    # -- Build tool requirements --
    "protobuf_java":        ["protobuf-compiler"],
    "antlr4":               [],
    "jflex":                [],
    "lombok":               [],

    # -- Testing --
    "mockito":              [],
    "junit":                [],
    "testng":               [],

    # -- Native image (GraalVM) --
    "graalvm_native_image": ["gcc", "zlib1g-dev"],
}

JAVA_ALWAYS_DEPS: List[str] = [
    "git",  # gradle/maven download from git repos
]

# Kotlin uses the same deps as Java (runs on JVM)
KOTLIN_PACKAGE_DEPS: Dict[str, List[str]] = JAVA_PACKAGE_DEPS.copy()
KOTLIN_ALWAYS_DEPS: List[str] = JAVA_ALWAYS_DEPS.copy()


# =============================================================================
# 8. C/C++ (CMake find_package names -> apt packages)
# =============================================================================
# CMake's find_package(Foo) looks for FindFoo.cmake or FooConfig.cmake.
# These are the apt packages that provide those cmake configs + headers + libs.

CMAKE_PACKAGE_DEPS: Dict[str, List[str]] = {
    # -- Common libraries --
    "Boost":                ["libboost-all-dev"],
    "OpenSSL":              ["libssl-dev"],
    "ZLIB":                 ["zlib1g-dev"],
    "BZip2":                ["libbz2-dev"],
    "LibLZMA":              ["liblzma-dev"],
    "CURL":                 ["libcurl4-openssl-dev"],
    "LibXml2":              ["libxml2-dev"],
    "LibXslt":              ["libxslt1-dev"],
    "Protobuf":             ["libprotobuf-dev", "protobuf-compiler"],
    "gRPC":                 ["libgrpc++-dev", "protobuf-compiler-grpc"],
    "Threads":              [],  # pthread is in libc
    "PkgConfig":            ["pkg-config"],
    "Git":                  ["git"],

    # -- Math / Science --
    "BLAS":                 ["libblas-dev"],
    "LAPACK":               ["liblapack-dev"],
    "Eigen3":               ["libeigen3-dev"],
    "GSL":                  ["libgsl-dev"],
    "FFTW3":                ["libfftw3-dev"],
    "HDF5":                 ["libhdf5-dev"],
    "NetCDF":               ["libnetcdf-dev"],

    # -- Graphics / GUI --
    "OpenGL":               ["libgl-dev", "libegl-dev"],
    "GLEW":                 ["libglew-dev"],
    "GLUT":                 ["freeglut3-dev"],
    "glfw3":                ["libglfw3-dev"],
    "SDL2":                 ["libsdl2-dev"],
    "SDL2_image":           ["libsdl2-image-dev"],
    "SDL2_ttf":             ["libsdl2-ttf-dev"],
    "SDL2_mixer":           ["libsdl2-mixer-dev"],
    "Vulkan":               ["libvulkan-dev"],
    "Qt5":                  ["qtbase5-dev", "qttools5-dev"],
    "Qt5Core":              ["qtbase5-dev"],
    "Qt5Widgets":           ["qtbase5-dev"],
    "Qt5Gui":               ["qtbase5-dev"],
    "Qt5Network":           ["qtbase5-dev"],
    "Qt6":                  ["qt6-base-dev"],
    "Qt6Core":              ["qt6-base-dev"],
    "GTK3":                 ["libgtk-3-dev"],
    "GTK4":                 ["libgtk-4-dev"],

    # -- Image / Media --
    "JPEG":                 ["libjpeg-dev"],
    "PNG":                  ["libpng-dev"],
    "TIFF":                 ["libtiff-dev"],
    "OpenCV":               ["libopencv-dev"],
    "FFmpeg":               ["libavformat-dev", "libavcodec-dev", "libavutil-dev",
                             "libswscale-dev", "libswresample-dev"],

    # -- Audio --
    "ALSA":                 ["libasound2-dev"],
    "PulseAudio":           ["libpulse-dev"],
    "PortAudio":            ["portaudio19-dev"],
    "Sndfile":              ["libsndfile1-dev"],

    # -- Serialization / IPC --
    "Flatbuffers":          ["flatbuffers-compiler", "libflatbuffers-dev"],
    "Cap'n Proto":          ["capnproto", "libcapnp-dev"],
    "Thrift":               ["libthrift-dev"],
    "ZeroMQ":               ["libzmq3-dev"],
    "RdKafka":              ["librdkafka-dev"],

    # -- Crypto --
    "Sodium":               ["libsodium-dev"],
    "GnuTLS":               ["libgnutls28-dev"],

    # -- System --
    "Curses":               ["libncurses-dev"],
    "Readline":             ["libreadline-dev"],
    "LibEvent":             ["libevent-dev"],
    "libev":                ["libev-dev"],
    "Libuv":                ["libuv1-dev"],
    "Systemd":              ["libsystemd-dev"],
    "DBus":                 ["libdbus-1-dev"],
    "LibUSB":               ["libusb-1.0-0-dev"],
    "Udev":                 ["libudev-dev"],
    "Cap":                  ["libcap-dev"],
    "PCAP":                 ["libpcap-dev"],

    # -- Database --
    "PostgreSQL":           ["libpq-dev"],
    "MySQL":                ["libmysqlclient-dev"],
    "SQLite3":              ["libsqlite3-dev"],

    # -- Misc --
    "GTest":                ["libgtest-dev"],
    "benchmark":            ["libbenchmark-dev"],
    "Catch2":               [],  # header-only, typically fetched by cmake
    "fmt":                  ["libfmt-dev"],
    "spdlog":               ["libspdlog-dev"],
    "yaml-cpp":             ["libyaml-cpp-dev"],
    "nlohmann_json":        ["nlohmann-json3-dev"],
    "RE2":                  ["libre2-dev"],
    "ICU":                  ["libicu-dev"],
    "Iconv":                [],  # part of libc on Linux
    "LibArchive":           ["libarchive-dev"],
    "PCRE2":                ["libpcre2-dev"],
    "RapidJSON":            ["rapidjson-dev"],
    "abseil":               ["libabsl-dev"],
    "gflags":               ["libgflags-dev"],
    "glog":                 ["libgoogle-glog-dev"],
    "LevelDB":              ["libleveldb-dev"],
    "RocksDB":              ["librocksdb-dev"],
    "Snappy":               ["libsnappy-dev"],
    "LZ4":                  ["liblz4-dev"],
    "Zstd":                 ["libzstd-dev"],
    "jemalloc":             ["libjemalloc-dev"],
    "tcmalloc":             ["libgoogle-perftools-dev"],
}

CPP_ALWAYS_DEPS: List[str] = [
    "build-essential",
    "cmake",
    "pkg-config",
]


# =============================================================================
# 9. ELIXIR (hex packages -> apt packages)
# =============================================================================
# Focus: NIFs (Native Implemented Functions) that compile C code.

ELIXIR_PACKAGE_DEPS: Dict[str, List[str]] = {
    # -- Database --
    "postgrex":             [],  # pure Elixir
    "ecto_sql":             [],
    "myxql":                [],  # pure Elixir
    "exqlite":              ["gcc", "libsqlite3-dev"],  # NIF wrapping sqlite3
    "ecto_sqlite3":         ["gcc", "libsqlite3-dev"],

    # -- Crypto --
    "bcrypt_elixir":        ["gcc", "make"],
    "argon2_elixir":        ["gcc", "make"],
    "comeonin":             [],  # pure Elixir wrapper
    "pbkdf2_elixir":        [],  # pure Elixir

    # -- JSON / parsing --
    "jason":                [],  # pure Elixir
    "jiffy":                ["gcc", "make"],  # NIF JSON parser
    "fast_yaml":            ["libyaml-dev", "gcc", "make"],
    "fast_xml":             ["libexpat1-dev", "gcc", "make"],
    "html5ever":            ["cargo"],  # Rust NIF via Rustler

    # -- Image --
    "image":                ["libvips-dev"],  # via vix
    "vix":                  ["libvips-dev", "gcc", "make", "pkg-config"],
    "mogrify":              ["imagemagick"],
    "thumbnex":             ["ffmpeg"],

    # -- System / Network --
    "ssl_verify_fun":       [],
    "gun":                  [],  # pure Erlang
    "ranch":                [],
    "cowboy":               [],

    # -- Misc NIFs --
    "rustler":              ["cargo"],  # Rust-powered NIFs
    "zigler":               [],  # Zig-powered NIFs
    "explorer":             ["cargo"],  # data frames, Rust NIF
    "nx":                   [],  # pure Elixir (EXLA backend needs separate deps)
    "exla":                 ["gcc", "python3", "cmake"],  # compiles XLA
    "evision":              ["gcc", "cmake", "python3"],  # OpenCV NIF
    "crc32cer":             ["gcc", "make"],
    "snappyer":             ["gcc", "make"],
    "ezstd":                ["gcc", "make"],
    "erlavro":              [],  # pure Erlang
}

ELIXIR_ALWAYS_DEPS: List[str] = [
    "build-essential",
    "git",
]


# =============================================================================
# 10. C# / .NET (NuGet packages -> apt packages)
# =============================================================================
# .NET SDK base image includes most needed tools. These are for native interop.

CSHARP_PACKAGE_DEPS: Dict[str, List[str]] = {
    # -- Database --
    "Npgsql":               ["libpq-dev"],  # optional: managed driver works without
    "MySqlConnector":       [],  # managed driver
    "Microsoft.Data.Sqlite": [],  # bundles e_sqlite3

    # -- Image --
    "SkiaSharp":            ["libfontconfig1-dev"],  # native skia bindings
    "ImageSharp":           [],  # pure managed
    "Magick.NET":           ["libmagickwand-dev"],

    # -- Crypto --
    "libsodium":            ["libsodium-dev"],

    # -- System --
    "Tmds.DBus":            ["libdbus-1-dev"],
    "LibGit2Sharp":         ["libgit2-dev"],

    # -- gRPC --
    "Grpc.Core":            [],  # ships native libs
    "Grpc.Net.Client":      [],  # managed

    # -- Compression --
    "ZstdSharp":            [],  # managed port
    "K4os.Compression.LZ4": [],  # managed
    "Snappier":             [],  # managed

    # -- GUI --
    "Avalonia":             ["libx11-dev", "libice-dev", "libsm-dev", "libfontconfig1-dev"],
    "GtkSharp":             ["libgtk-3-dev"],

    # -- Misc --
    "StackExchange.Redis":  [],
    "NATS.Client":          [],
    "RabbitMQ.Client":      [],
}

CSHARP_ALWAYS_DEPS: List[str] = [
    "git",
]


# =============================================================================
# 11. SWIFT (SPM packages -> apt packages)
# =============================================================================
# Swift on Linux needs system libraries for Foundation features that are native on macOS.

SWIFT_PACKAGE_DEPS: Dict[str, List[str]] = {
    # -- Foundation / core --
    "swift_nio":            [],  # pure Swift
    "swift_nio_ssl":        ["libssl-dev"],
    "swift_nio_transport_services": [],  # macOS only, no-op on Linux
    "swift_crypto":         [],  # pure Swift (on Linux)

    # -- Web frameworks --
    "vapor":                ["libssl-dev", "libz-dev"],
    "perfect":              ["libssl-dev", "libcurl4-openssl-dev"],
    "kitura":               ["libssl-dev", "libcurl4-openssl-dev"],

    # -- Database --
    "fluent_postgres_driver": ["libpq-dev"],
    "fluent_mysql_driver":  ["libmysqlclient-dev"],
    "fluent_sqlite_driver": ["libsqlite3-dev"],
    "postgres_nio":         ["libpq-dev"],
    "mysql_nio":            [],  # pure Swift MySQL protocol

    # -- Parsing / Data --
    "swift_protobuf":       [],  # pure Swift (but protoc needed at build time)
    "grpc_swift":           ["libnghttp2-dev", "libssl-dev"],
    "yams":                 ["libyaml-dev"],
    "swiftxml":             ["libxml2-dev"],
    "cmark":                ["libcmark-dev"],

    # -- Image --
    "swift_gd":             ["libgd-dev"],
    "swift_vips":           ["libvips-dev"],

    # -- System --
    "curl":                 ["libcurl4-openssl-dev"],
    "czmq":                 ["libzmq3-dev", "libczmq-dev"],
    "clibsodium":           ["libsodium-dev"],
    "swift_backtrace":      [],
    "swift_log":            [],
    "swift_metrics":        [],
}

SWIFT_ALWAYS_DEPS: List[str] = [
    "libcurl4-openssl-dev",  # Swift Foundation uses libcurl on Linux
    "libxml2-dev",           # Swift Foundation uses libxml2 on Linux
    "git",
]


# =============================================================================
# 12. LEAN 4 (lake packages -> apt packages)
# =============================================================================
# Lean 4 is self-contained in the Docker image. Only git is needed for Lake
# to fetch dependencies from GitHub.

LEAN_PACKAGE_DEPS: Dict[str, List[str]] = {}

LEAN_ALWAYS_DEPS: List[str] = [
    "git",
]


# =============================================================================
# VERSION-SPECIFIC OVERRIDES
# =============================================================================
# Some packages need different deps on different language versions.
# Structure: { (language, pkg_name): { version_constraint: [extra_deps] } }

VERSION_OVERRIDES: Dict[Tuple[str, str], Dict[str, List[str]]] = {
    # Python 3.12 removed distutils; packages that relied on it may need setuptools
    ("python", "numpy"): {
        ">=3.12": [],  # numpy 1.26+ ships Python 3.12 wheels
    },
    # Python 3.11- needs tomli (3.11+ has tomllib in stdlib)
    ("python", "tomli"): {
        "<3.11": [],  # needed but no system deps
    },
}


# =============================================================================
# LOOKUP API
# =============================================================================


def _normalize_package_name(name: str, language: str) -> str:
    """Normalize a package name for lookup.

    Python: lowercase, hyphens to underscores (pip normalization).
    Node: lowercase, slashes to underscores (scoped packages).
    C/C++: preserve original casing (CMake find_package names are case-sensitive).
    C#/.NET: preserve original casing (NuGet package IDs are case-preserving).
    Ruby: lowercase, hyphens to underscores.
    Others: lowercase, hyphens to underscores.
    """
    name = name.strip()
    # CMake and NuGet package names are case-sensitive -- don't lowercase them
    if language in ("cpp", "c", "c++", "csharp"):
        return name
    name = name.lower()
    if language == "node":
        # Handle scoped packages: @scope/pkg -> scope_pkg or just @scope/pkg -> pkg
        if name.startswith("@"):
            name = name.lstrip("@")
        name = name.replace("/", "_")
    name = name.replace("-", "_")
    return name


# Master registry: language -> (package_deps_dict, always_deps_list)
_REGISTRY: Dict[str, Tuple[Dict[str, List[str]], List[str]]] = {
    "python":       (PYTHON_PACKAGE_DEPS, PYTHON_ALWAYS_DEPS),
    "javascript":   (NODE_PACKAGE_DEPS, NODE_ALWAYS_DEPS),
    "typescript":   (NODE_PACKAGE_DEPS, NODE_ALWAYS_DEPS),
    "node":         (NODE_PACKAGE_DEPS, NODE_ALWAYS_DEPS),
    "ruby":         (RUBY_PACKAGE_DEPS, RUBY_ALWAYS_DEPS),
    "rust":         (RUST_PACKAGE_DEPS, RUST_ALWAYS_DEPS),
    "go":           (GO_PACKAGE_DEPS, GO_ALWAYS_DEPS),
    "java":         (JAVA_PACKAGE_DEPS, JAVA_ALWAYS_DEPS),
    "kotlin":       (KOTLIN_PACKAGE_DEPS, KOTLIN_ALWAYS_DEPS),
    "cpp":          (CMAKE_PACKAGE_DEPS, CPP_ALWAYS_DEPS),
    "c":            (CMAKE_PACKAGE_DEPS, CPP_ALWAYS_DEPS),
    "c++":          (CMAKE_PACKAGE_DEPS, CPP_ALWAYS_DEPS),
    "elixir":       (ELIXIR_PACKAGE_DEPS, ELIXIR_ALWAYS_DEPS),
    "csharp":       (CSHARP_PACKAGE_DEPS, CSHARP_ALWAYS_DEPS),
    "swift":        (SWIFT_PACKAGE_DEPS, SWIFT_ALWAYS_DEPS),
    "lean":         (LEAN_PACKAGE_DEPS, LEAN_ALWAYS_DEPS),
}

# PHP is special: it has extension deps (apt + install cmd), not just apt deps.
# Access it via lookup_php_extension() or the unified lookup_system_deps() API.


def lookup_system_deps(language: str, package_name: str) -> Optional[List[str]]:
    """Look up the system (apt) packages needed to build/install a language package.

    Returns:
      - List[str]: the apt packages needed (may be empty [] meaning "known, no deps needed")
      - None: package not in our mapping (unknown -- might need deps, might not)

    For PHP extensions (ext-foo), use lookup_php_extension() for richer data.
    """
    lang = language.lower()

    # PHP extension shortcut
    if lang == "php" and package_name.startswith("ext-"):
        ext_name = package_name[4:]  # strip "ext-"
        info = lookup_php_extension(ext_name)
        if info is not None:
            return info.get("apt", [])
        return None

    entry = _REGISTRY.get(lang)
    if entry is None:
        return None

    pkg_deps, _ = entry
    normalized = _normalize_package_name(package_name, lang)
    return pkg_deps.get(normalized)


def get_always_deps(language: str) -> List[str]:
    """Return the system packages that should always be installed for a given language.

    These go into the Dockerfile regardless of which specific packages the project uses.
    Returns [] for unknown languages.
    """
    lang = language.lower()
    if lang == "php":
        return PHP_ALWAYS_DEPS
    entry = _REGISTRY.get(lang)
    if entry is None:
        return []
    _, always = entry
    return list(always)


def lookup_php_extension(ext_name: str) -> Optional[dict]:
    """Look up a PHP extension by name (without the ext- prefix).

    Returns dict with keys: apt, install_cmd, and optionally configure.
    Returns None if the extension is not in our mapping.
    """
    return PHP_EXTENSION_DEPS.get(ext_name.lower())


def infer_system_deps(language: str, packages: List[str]) -> List[str]:
    """Given a language and list of package names, return the union of all required
    system deps (including always-deps for that language).

    This is the primary API for step1_detect: hand it the parsed key_deps list,
    get back the full set of apt packages to install.

    Returns a sorted, deduplicated list.
    """
    lang = language.lower()
    deps: Set[str] = set()

    # Always-needed deps for this language
    deps.update(get_always_deps(lang))

    # Per-package deps
    for pkg in packages:
        pkg_deps = lookup_system_deps(lang, pkg)
        if pkg_deps is not None:
            deps.update(pkg_deps)

    return sorted(deps)


def get_all_known_packages(language: str) -> List[str]:
    """Return all package names we have mappings for in a given language.

    Useful for diagnostics and reporting coverage.
    """
    lang = language.lower()
    if lang == "php":
        return sorted(PHP_EXTENSION_DEPS.keys())
    entry = _REGISTRY.get(lang)
    if entry is None:
        return []
    pkg_deps, _ = entry
    return sorted(pkg_deps.keys())


def coverage_report() -> Dict[str, int]:
    """Return a dict of language -> number of mapped packages.

    Useful for CI and docs.
    """
    result: Dict[str, int] = {}
    seen_languages: Set[str] = set()
    for lang, (pkg_deps, _) in _REGISTRY.items():
        # Avoid double-counting aliases (node/javascript/typescript all share NODE_PACKAGE_DEPS)
        lang_id = id(pkg_deps)
        if lang_id in seen_languages:
            continue
        seen_languages.add(lang_id)
        result[lang] = len(pkg_deps)
    result["php"] = len(PHP_EXTENSION_DEPS)
    return result
