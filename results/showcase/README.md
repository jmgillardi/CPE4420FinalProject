# Virtual-display video run

The observed terminal output was `Decode + grayscale + Sobel + display FPS: 5.98`.
This observation was communicated separately from the original benchmark archive.
For the raw evidence, place `virtual_display_fps.txt` from the Pi in this
directory. The log should contain the final `RESULT` line with frame
count, wall time, and the completion and last-frame check flags.

The video is decoded and processed at its source resolution, 3840 × 2160.
The display window requests 960 × 540 inside a 1280 × 720 Xvfb screen. This
measures rendering to a virtual display on the Pi.

With the OpenCV development package, Xvfb and xauth installed on the Pi:

```bash
g++ -std=c++17 -O3 -Wall -Wextra -pedantic -pthread -ffp-contract=off sobel_showcase.cpp -o sobel_showcase $(pkg-config --cflags --libs opencv4)
set -o pipefail
QT_QPA_PLATFORM=xcb xvfb-run -a -s "-screen 0 1280x720x24" \
  ./sobel_showcase --mode video --display \
  --input /path/to/bbb_sunflower_2160p_60fps_normal.mp4 \
  --version persistent --threads 4 --seconds 300 \
  --output results/showcase/last_edge.png \
  2>&1 | tee results/showcase/virtual_display_fps.txt
```
