#!/bin/sh
# Build leptonica and Tesseract from the verified upstream tarballs into PREFIX.
#
# Tesseract is pinned to 5.3.4: 5.5.0 and 5.5.4 drop Persian text lines in layout analysis
# on the project's benchmark fixtures (PHASE_3.md §3.4), 5.3.x does not.
#
# Minimal build (Phase 3, docs/phases/PHASE_3.md): the library only receives raw pixel
# buffers from Pillow, so every image codec is disabled. In particular there is no
# libtiff, so the GPL-2+ JBIG-KIT library that Debian's libtiff links is never involved.
# No curl, no libarchive, no OpenMP, no OpenCL, no training tools, no -march=native
# (Tesseract selects SIMD code paths at run time, so the build runs on any x86-64 CPU).
#
# Usage: build_tesseract.sh SRC_DIR PREFIX   (SRC_DIR holds the two .orig tarballs)
set -eu
SRC=$1
PREFIX=$2
JOBS=$(nproc)
cd "$SRC"
tar xzf leptonlib_1.86.0.orig.tar.gz
tar xzf tesseract_5.3.4.orig.tar.gz

cmake -S leptonica-1.86.0 -B build-lept -G Ninja \
  -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$PREFIX" -DBUILD_SHARED_LIBS=ON \
  -DBUILD_PROG=OFF -DSW_BUILD=OFF \
  -DENABLE_ZLIB=OFF -DENABLE_PNG=OFF -DENABLE_GIF=OFF -DENABLE_JPEG=OFF \
  -DENABLE_TIFF=OFF -DENABLE_WEBP=OFF -DENABLE_OPENJPEG=OFF
cmake --build build-lept -j "$JOBS"
cmake --install build-lept

cmake -S tesseract-5.3.4 -B build-tess -G Ninja \
  -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$PREFIX" -DBUILD_SHARED_LIBS=ON \
  -DCMAKE_PREFIX_PATH="$PREFIX" -DCMAKE_INSTALL_RPATH='$ORIGIN' -DSW_BUILD=OFF \
  -DOPENMP_BUILD=OFF -DGRAPHICS_DISABLED=ON -DENABLE_NATIVE=OFF -DENABLE_OPENCL=OFF \
  -DBUILD_TRAINING_TOOLS=OFF -DBUILD_TESTS=OFF -DDISABLE_TIFF=ON -DDISABLE_ARCHIVE=ON \
  -DDISABLE_CURL=ON -DINSTALL_CONFIGS=OFF
cmake --build build-tess -j "$JOBS"
cmake --install build-tess
