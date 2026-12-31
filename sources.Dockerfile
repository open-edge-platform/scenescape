# -*- mode: Fundamental; indent-tabs-mode: nil -*-

# SPDX-FileCopyrightText: (C) 2024 - 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

FROM debian:13@sha256:db311a288aef4e4e0a3c2c1de9a948150774c7a16ac449fc117c899faff8902c AS source-grabber

RUN echo "deb-src http://deb.debian.org/debian trixie main contrib non-free non-free-firmware" >> /etc/apt/sources.list \
    && echo "deb-src http://security.debian.org/debian-security trixie-security main" >> /etc/apt/sources.list \
    && echo "deb-src http://deb.debian.org/debian trixie-updates main" >> /etc/apt/sources.list
RUN apt-get update && apt-get install -y --no-install-recommends dpkg-dev

WORKDIR /sources/deb
RUN apt-get source --download-only \
    abseil \
    alsa-lib \
    aom \
    apache2 \
    apparmor \
    apr \
    apr-util \
    apt \
    armadillo \
    arpack \
    brotli \
    bzip2 \
    c-blosc \
    ca-certificates \
    cairo \
    cfitsio \
    charls \
    chromaprint \
    cjson \
    codec2 \
    curl \
    cyrus-sasl2 \
    dav1d \
    dbus \
    double-conversion \
    e2fsprogs \
    elfutils \
    expat \
    ffmpeg \
    fftw3 \
    flac \
    flite \
    fontconfig \
    fonts-dejavu \
    freetype \
    freexl \
    fribidi \
    fyba \
    game-music-emu \
    gcc-14 \
    gdal \
    gdbm \
    gdcm \
    gdk-pixbuf \
    geos \
    giflib \
    git \
    glib2.0 \
    glibc \
    gnupg2 \
    gnutls28 \
    gosu \
    gpgme1.0 \
    graphite2 \
    harfbuzz \
    hdf5 \
    highway \
    hwloc \
    icu \
    imath \
    jackd2 \
    jansson \
    jbigkit \
    jpeg-xl \
    json-c \
    keyutils \
    krb5 \
    lame \
    lapack \
    lcms2 \
    leptonlib \
    lerc \
    libaec \
    libarchive \
    libass \
    libassuan \
    libasyncns \
    libavc1394 \
    libavif \
    libbluray \
    libbs2b \
    libcaca \
    libcdio \
    libcdio-paranoia \
    libdatrie \
    libdc1394 \
    libde265 \
    libdecor-0 \
    libdeflate \
    libdrm \
    libdvdnav \
    libdvdread \
    libedit \
    liberror-perl \
    libevdev \
    libgav1 \
    libgcrypt20 \
    libgeotiff \
    libglvnd \
    libgpg-error \
    libgsm \
    libgudev \
    libhdf4 \
    libheif \
    libice \
    libidn2 \
    libiec61883 \
    libinput \
    libjpeg-turbo \
    libkml \
    libksba \
    libmysofa \
    libogg \
    libopenmpt \
    libpciaccess \
    libpgm \
    libplacebo \
    libpng1.6 \
    libpsl \
    librabbitmq \
    libraw1394 \
    librist \
    librsvg \
    librttopo \
    libsamplerate \
    libsdl2 \
    libsm \
    libsndfile \
    libsodium \
    libsoxr \
    libssh \
    libssh2 \
    libtasn1-6 \
    libthai \
    libtheora \
    libtirpc \
    libtool \
    libudfread \
    libunibreak \
    libunistring \
    libusb-1.0 \
    libva \
    libvdpau \
    libvidstab \
    libvorbis \
    libvpl \
    libvpx \
    libwacom \
    libwebp \
    libx11 \
    libxau \
    libxcb \
    libxcursor \
    libxdmcp \
    libxext \
    libxfixes \
    libxi \
    libxkbcommon \
    libxml2 \
    libxrandr \
    libxrender \
    libxshmfence \
    libxss \
    libxv \
    libxxf86vm \
    libyuv \
    lilv \
    llvm-toolchain-19 \
    lm-sensors \
    lua5.4 \
    mariadb \
    mbedtls \
    md4c \
    media-types \
    mesa \
    mosquitto \
    mpg123 \
    mtdev \
    mysql-defaults \
    netcat-openbsd \
    netcdf \
    nghttp2 \
    nghttp3 \
    ngtcp2 \
    norm \
    npth \
    nspr \
    nss \
    numactl \
    ocl-icd \
    ogdi-dfsg \
    onetbb \
    openal-soft \
    opencv \
    openexr \
    openjpeg2 \
    openldap \
    openssl \
    opus \
    p11-kit \
    pango1.0 \
    pcre2 \
    perl \
    pinentry \
    pixman \
    pocketsphinx \
    poppler \
    postgresql-17 \
    procps \
    proj \
    protobuf \
    pulseaudio \
    python-packaging \
    python-pip \
    python3-defaults \
    python3.13 \
    qhull \
    qtbase-opensource-src \
    rtmpdump \
    rubberband \
    rust-rav1e \
    serd \
    shared-mime-info \
    shine \
    slang2 \
    snappy \
    socket++ \
    sord \
    spatialite \
    speex \
    sphinxbase \
    sratom \
    srt \
    sudo \
    svt-av1 \
    tesseract \
    tiff \
    twolame \
    unixodbc \
    uriparser \
    vulkan-loader \
    wayland \
    wget \
    wheel \
    x264 \
    x265 \
    xcb-util \
    xcb-util-image \
    xcb-util-keysyms \
    xcb-util-renderutil \
    xcb-util-wm \
    xerces-c \
    xkeyboard-config \
    xorg \
    xorg-sgml-doctools \
    xorgproto \
    xtrans \
    xvidcore \
    xz-utils \
    z3 \
    zeromq3 \
    zimg \
    zix \
    zlib \
    zvbi

WORKDIR /sources/python
RUN apt-get update && apt-get install --no-install-recommends -y ca-certificates git
RUN : \
    ; git clone --depth 1 https://github.com/certifi/python-certifi \
    ; git clone --depth 1 https://github.com/dranjan/python-plyfile \
    ; git clone --depth 1 https://github.com/eclipse-paho/paho.mqtt.python \
    ; git clone --depth 1 https://github.com/ijl/orjson \
    ; git clone --depth 1 https://github.com/jab/bidict \
    ; git clone --depth 1 https://github.com/psycopg/psycopg2 \
    ; git clone --depth 1 https://github.com/tqdm/tqdm

WORKDIR /sources/conan
RUN : \
    ; git clone --depth 1 https://github.com/autotools-mirror/autoconf \
    ; git clone --depth 1 https://github.com/autotools-mirror/automake \
    ; git clone --depth 1 https://github.com/autotools-mirror/libtool \
    ; git clone --depth 1 https://github.com/autotools-mirror/m4 \
    ; git clone --depth 1 https://github.com/eclipse/paho.mqtt.c \
    ; git clone --depth 1 https://github.com/eclipse/paho.mqtt.cpp \
    ; git clone --depth 1 https://github.com/eigenteam/eigen-git-mirror \
    ; git clone --depth 1 https://github.com/gcc-mirror/gcc

WORKDIR /sources/other
RUN : \
    ; git clone --depth 1 https://github.com/mozilla/geckodriver \
    ; git clone --depth 1 https://github.com/mirror/busybox

FROM debian:13@sha256:db311a288aef4e4e0a3c2c1de9a948150774c7a16ac449fc117c899faff8902c

COPY --from=source-grabber /sources /sources
COPY third-party-programs.txt /sources
WORKDIR /sources

USER nobody
