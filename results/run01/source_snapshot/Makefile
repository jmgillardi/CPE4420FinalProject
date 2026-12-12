CXX := g++
CXXFLAGS := -std=c++17 -O3 -Wall -Wextra -pedantic -pthread -ffp-contract=off
OPENCV_CFLAGS := $(shell pkg-config --cflags opencv4)
OPENCV_LIBS := $(shell pkg-config --libs opencv4)

.PHONY: all clean test
all: sobel_final

sobel_final: main.cpp Makefile
	$(CXX) $(CXXFLAGS) $(OPENCV_CFLAGS) main.cpp -o $@ $(OPENCV_LIBS)

test: sobel_final
	./sobel_final --self-test

clean:
	rm -f sobel_final
