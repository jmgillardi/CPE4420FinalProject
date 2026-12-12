# 4K Sobel on Raspberry Pi 4

The recommended version uses four persistent workers, each with a private
three-row grayscale buffer. It took 37.822 ms per frame in the preloaded
image benchmark (3.71× faster than the serial reference). The separate
virtual-display run reported 5.98 FPS including decode, grayscale, Sobel,
and display. The two measurements have different timing boundaries.

## Build, test, and inspect an output

On the Pi, the program uses GCC, C++17, OpenCV 4.10 with FFmpeg, and
POSIX threads. The formal runner also uses Python 3 and Linux perf.
The supplied course video is needed for extraction or video measurements.
Keep it outside the repository.

```bash
make -j1
./sobel_final --self-test
./sobel_final --mode check --input results/run01/input.png --version persistent --threads 4
./sobel_final --mode image --input results/run01/input.png --version persistent --threads 4 --output edge.png
./sobel_final --mode benchmark --input results/run01/input.png --version persistent --threads 4 --iterations 100
```

For another complete experiment, use a new output directory:

```bash
python3 run_project.py --video /path/to/bbb_sunflower_2160p_60fps_normal.mp4 --output results/new_run
```

See the detailed [README.txt](README.txt) for options, dependencies, and
benchmark controls. [HYPOTHESES.txt](HYPOTHESES.txt) contains the predictions
written before measurement.

## Where the results are

- [results/run01](results/run01): all 60 primary timings, warm-ups, original
  counters, representative input and validated outputs, build information,
  and thermal logs. Start with [timing_summary.csv](results/run01/timing_summary.csv)
  and [correctness.csv](results/run01/correctness.csv).
- [counter_locations.csv](results/recovery01/counter_locations.csv): index
  of accepted counter blocks. Treat the path starting at `results/` as
  relative to this repository; the prefix is the original path on the Pi.
  Use the recovered persistent 4-worker block. The corresponding original
  block hit a thermal warning and remains in the archive only as diagnostic
  evidence. The clean primary timings in `run01` remain valid.
- [video_result.json](results/recovery01/video_result.json): archived
  no-display video run (6.39 FPS end to end, 21.70 FPS in processing only).
  The log and last verified output are in the matching recovery subfolder.
- [results/showcase](results/showcase): virtual-display reproduction
  command, before-and-after image, and location for the separate raw log.
