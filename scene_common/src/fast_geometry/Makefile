# SPDX-FileCopyrightText: (C) 2024 - 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

# Target library name.
TARGET=fast_geometry

# List of source files to build.
SRC= \
    line.cpp \
    point.cpp \
    polygon.cpp \
    rectangle.cpp \

OBJS=$(patsubst %.cpp,%.oxx,$(SRC))

# Compile time flags. Need c++17 for std::variant.
CFLAGS = -O3 -Wall --shared -std=c++17 -fPIC -Werror -Wall -Wextra

# Security hardening flags (Intel Secure Coding Standards)
CFLAGS += -fstack-protector-strong
CFLAGS += -fstack-clash-protection
CFLAGS += -U_FORTIFY_SOURCE -D_FORTIFY_SOURCE=3
CFLAGS += -Wformat -Wformat-security
CFLAGS += -fno-strict-overflow
CFLAGS += -fno-delete-null-pointer-checks

# Add pybind needed flags
CFLAGS +=$(shell python3 -m pybind11 --includes)
# Python.h must come before any system header, otherwise newer glibc
# (Ubuntu 26.04) fails -Werror on the _POSIX_C_SOURCE redefinition
CFLAGS += -include Python.h

# Add opencv flags
CFLAGS +=$(shell pkg-config --cflags opencv4)

# Add/Remove sanity checks as desired
#CFLAGS += -DENABLE_MATRIX_CHECKS
#CFLAGS += -DENABLE_RECTANGLE_CHECKS

# Define Library name for bindings
CFLAGS += -DLIBRARY_NAME=$(TARGET)

# Build with debug code on (mostly prints)
#CFLAGS += -DDEBUG_GEOM -g

# Linking flags, for opencv
LDFLAGS=$(shell pkg-config --libs opencv4)

# Security hardening linker flags (Intel Secure Coding Standards)
LDFLAGS += -Wl,-z,relro,-z,now
LDFLAGS += -Wl,-z,noexecstack

# Suffix used for pybind library name (python3-config is not part of venvs)
LIB_SUFFIX=$(shell python3 -c "import sysconfig; print(sysconfig.get_config_var('EXT_SUFFIX'))")

# Find python version
PYTHON_VERSION = $(shell python3 -c "import sys; print(f'python{sys.version_info.major}.{sys.version_info.minor}')")

# Rules: How to build .oxx from .cpp
%.oxx: %.cpp
	g++ $(CFLAGS) -c $? -o $@

# Link the target library
$(TARGET): $(OBJS) bindings.oxx
	g++ $(CFLAGS) $(OBJS) bindings.oxx -o $(TARGET)$(LIB_SUFFIX) $(LDFLAGS)

# Clean library and intermediate files
clean:
	rm -f $(TARGET) $(OBJS) bindings.oxx

PYTHON_SITE_PACKAGES=$(shell python3 -c "import site; print(site.getsitepackages()[0])")

# Where to install final library
install: $(TARGET)
	mkdir -p $(PYTHON_SITE_PACKAGES)/$(TARGET)
	install $(TARGET)$(LIB_SUFFIX) $(PYTHON_SITE_PACKAGES)/$(TARGET)/$(TARGET)$(LIB_SUFFIX)
	install init.py $(PYTHON_SITE_PACKAGES)/$(TARGET)/__init__.py

all: $(TARGET)

.DEFAULT_GOAL := all
