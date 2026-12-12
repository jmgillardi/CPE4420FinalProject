GRAYSCALE AND SOBEL FINAL PROJECT

This package implements the November proposal on a Raspberry Pi with one
serial reference, independent streaming bands, and persistent workers.
All source is in main.cpp. The earlier labs can remain in their own folders.
All performance claims must come from new runs on your own Raspberry Pi.

REQUIREMENTS
Raspberry Pi OS 64 bit, GCC with C++17, Python 3, OpenCV 4.10 development
files, pkg-config, and linux-perf. These were installed during the labs.
The input for final measurements must be the supplied 4K60 Big Buck Bunny.
There is no GUI or Python OpenCV dependency. Only one decoded frame is kept
for image benchmarking. Video uses one FFmpeg decoder thread to limit RAM.

BUILD AND TEST
  make -j1
  make test
  python3 tests.py

Make test runs the C++ test suite. tests.py adds independent Python grayscale,
Sobel, and FNV calculations, parses output pixels, and checks measurement
normalization. Temporary test timings are development checks, not Pi results.

VERSIONS
reference --threads 1
  Direct serial three-row streaming. This is the proposed reference and the
  denominator for reported speedup. It creates no background worker.
buffered --threads 1
  Optional memory control: writes the whole grayscale image, then Sobel.
  Same arithmetic, calling thread, flags, input, and output as reference.
bands --threads N
  Each independent horizontal band owns three reusable grayscale rows and
  writes disjoint Sobel output rows. Each processing call creates N actual
  threads and joins them. Even bands with N=1 creates a real worker.
persistent --threads N
  Identical bands and arithmetic, but a pool is created once before timing.
  A generation number, start condition variable, completion count, and done
  condition variable coordinate work. The main thread waits before reusing
  input or output. Workers sleep between jobs. No polling or busy waiting.

The two proposed architectural changes are work/buffer partitioning and
worker lifetime. Changing N is an additional scaling experiment. Buffered
versus reference supplies an additional isolated memory-dataflow comparison.

ARITHMETIC
  gray = uint8_t(0.2126R + 0.7152G + 0.0722B + 0.5)
  Sobel magnitude = int(sqrt(gx*gx + gy*gy)), saturated at 255.
OpenCV input uses BGR order. Output is (width-2) by (height-2): no padded
border is emitted. Every output pixel is written every iteration. All
versions use -O3, automatic vectorization enabled, and -ffp-contract=off.
The latter preserves consistent floating-point rounding; no fast-math or
approximate arithmetic is introduced. Enabled vectorization does not prove
that a particular loop vectorized.

MEMORY AND HALOS
For input width W and height H:
  color pixels: 3*W*H bytes (logical payload)
  cropped Sobel output: (W-2)*(H-2) bytes
  buffered grayscale: W*H bytes
  reference grayscale: 3*W bytes
  bands/persistent grayscale: 3*N*W bytes, including buffers for empty bands
Only line-buffer payload is counted in these grayscale storage formulas;
thread stacks, allocator metadata, synchronization objects, decoder memory,
color input, and final output are additional costs.
If A=min(N,H-2) bands are nonempty, grayscale work per frame is
W*(H+2*(A-1)) pixels; redundant halo work is 2*(A-1)*W pixels. Every worker
calculates its own halos. No worker consumes another worker's grayscale.
Consecutive output regions are [floor((H-2)*i/N),floor((H-2)*(i+1)/N)).
These formulas describe logical image work, not measured cache/DRAM traffic.

CORRECTNESS
The checksum is the assignment's 64-bit FNV-1a in row-major order, hashing
only final Sobel pixels. It is NOT the simple pixel sum from earlier labs.
Keep hashes as strings in JSON/CSV so 64-bit values are never rounded.
Check mode always reports max absolute pixel difference, differing pixels,
first mismatch coordinates, and differing pixels on the two output rows
beside internal band boundaries. Matching hashes alone do not locate errors.
The runner requires both hash and pixel agreement before benchmarking.
The synthetic suite checks flat images, vertical/horizontal edges, ramps,
varied colors, minimum sizes, uneven splits, empty regions, padded input and
output row strides, repeated changing frames, and pool destruction/reuse.
An independent direct-convolution oracle checks the optimized kernels.

GET ONE REPRESENTATIVE FRAME
  ./sobel_final --mode extract --input ../sobel_lab7/bbb_sunflower_2160p_60fps_normal.mp4 --frame 300 --output input.png
This decodes through zero-based frame 300 once, outside the image benchmark.

SAVE AN INSPECTABLE IMAGE
  ./sobel_final --mode image --input input.png --version persistent --threads 4 --output edge.png
  ./sobel_final --mode check --input input.png --version persistent --threads 4 --output checked_edge.png

MANUAL BENCHMARK EXAMPLES
  ./sobel_final --mode benchmark --input input.png --version reference --threads 1 --iterations 100
  ./sobel_final --mode benchmark --input input.png --version bands --threads 4 --iterations 100
  ./sobel_final --mode benchmark --input input.png --version persistent --threads 4 --iterations 100
Image loading, all row/image buffers, pool creation, and thread-vector
capacity allocation happen before the repeated timer. Bands thread launch
and join and persistent notification/wait happen inside each processing
call. A compiler signal fence after each call prevents repeated output stores
being combined; it applies to every implementation. No decode, logging,
checksum, display, or output file writes occur inside the repeated loop.
The final output is hashed exactly once after that loop. One JSON RESULT
record includes version, workers, iterations, time, hash, and memory counts.

AUTOMATIC SMOKE TEST
  python3 run_project.py --video ../sobel_lab7/bbb_sunflower_2160p_60fps_normal.mp4 --output results/smoke01 --smoke --iterations 2 --skip-perf
It tests the real video, validates each version, runs short benchmark calls,
and exercises video mode for two seconds or until EOF. These outputs are
explicitly marked smoke-only and cannot be used as final timing evidence.

FULL PI EXPERIMENT
Close unnecessary applications. Use the same PSU, cooling, stock clock,
physical position, and CPU governor throughout. Read HYPOTHESES.txt first
and revise its predictions before examining new performance results.
  python3 run_project.py --video ../sobel_lab7/bbb_sunflower_2160p_60fps_normal.mp4 --output results/run01
The full script refuses formal collection away from a Raspberry Pi.
It saves source snapshots, compiler commands, system information, perf list,
and complete command logs. It extracts the same representative frame, runs
correctness tests, then pilots ALL configurations and increases ONE common
iteration count if needed. Pilots target at least three seconds of processing
for the fastest version; measured invocations must remain >=2 seconds.
Reference, buffered, fresh bands, and persistent bands all use the same
executable and flags. Both threaded families default to 1,2,3,4,8 workers.
Five independent measurements/configuration are collected, with a separate
warm-up invocation before each. Order rotates between rounds. Results report
median, minimum, maximum, range, and speedup relative to the serial reference.
There is no fixed number of video frames in image benchmark mode: each
invocation processes the same preloaded frame for the common iterations.

The runner checks thermal/power status before and after commands. Later
commands wait until temperature is within 5 C above the initial baseline.
It stops on current warnings or new historical warning bits. Cooling waits
may lengthen the experiment considerably. Keep all logs if a run stops.
Use a NEW --output directory for every experiment; old data is not overwritten.
--iterations changes the initial pilot count; --runs must be >=5 for formal
collection. --threads accepts comma-separated runtime counts from 1 to 64.

HARDWARE COUNTERS
The runner collects five repetitions of each small set for the serial
reference, buffered control, bands at 4 workers, persistent at 4 workers,
and the selected fastest configuration if it differs:
  cycles:u,instructions:u
  cache-references:u,cache-misses:u
  task-clock
It uses the same input and common iterations. Every command and original
counter CSV are saved. Hardware counts include worker threads. Counter
values are process totals: allocation, input loading, final hash, reporting,
and startup are included by perf, even though the program timer excludes them.
Amortization is imperfect, especially for faster configurations. Discuss
that limitation. Never mix perf process elapsed time with the primary
processing-only timings when calculating speedup.
Missing perf, denied events, and unsupported events are retained as errors
and N/A values; the script does not change policy or run the benchmark with
sudo. Active counter percentages below 95% stop collection for investigation.
Counter counts/frame divide by iterations, not by iterations times five.
counter_samples.csv retains event units exactly. Unlabeled task-clock values
remain labeled unspecified; do not silently interpret them as milliseconds.
Generic cache events are not automatically a specific cache level.
The full raw work-set files permit IPC calculation from instructions/cycles
within the same invocation; cache misses/references within each cache set
permit miss-rate calculation. A change in rate is not the same as a change
in total misses. Cache or cycle counts alone cannot prove a bottleneck.

FINAL VIDEO FPS
After timing and counters, the script selects the lowest-median validated
configuration and runs actual video processing for >=300 wall seconds or
until EOF. New frames are decoded each iteration; this is separate from the
same-image microbenchmark. It records both:
  processing_fps = frames / summed grayscale+Sobel elapsed seconds
  end_to_end_fps = frames / wall seconds including decoding and progress
It saves the final edge image and checks that final frame against reference
outside the measured video interval. It also records whether EOF or the
requested duration stopped the run. Ctrl+C makes the run incomplete.
Manual example after choosing a measured version:
  ./sobel_final --mode video --input ../sobel_lab7/bbb_sunflower_2160p_60fps_normal.mp4 --version persistent --threads 4 --seconds 300 --output final_edge.png

RESULTS AND SUBMISSION
  status.txt                 overall completion or smoke-only status
  summary.txt                readable median/range timing table
  timing_samples.csv         each independent measured processing run
  timing_summary.csv         median/min/max/range/speedup by version/count
  memory.csv                 intermediate bytes and logical halo work
  correctness.csv            required hashes and pixel differences
  check_*.png                representative outputs for inspection
  final_selection.json       empirical fastest tested version and count
  video.txt                  complete final FPS run output and command
  video_result.json          processing FPS, end-to-end FPS, duration, EOF
  final_video_edge.png       final video output for inspection
  counter_samples.csv        counter values, units, active%, availability
  counter_summary.csv        median per-frame event values
  counter_derived.csv        IPC and cache miss rate from paired events
  counter_availability.csv   unavailable or denied counter attempts, if any
  self_test.txt, extraction.txt, input.png, timings/, perf/
  *_before.txt, *_after.txt, *_waiting_*.txt
  settings.json, iterations.txt, system.txt, build_commands.txt, perf_list.txt
  source_snapshot/, hypotheses_before_measurement.txt
  input_sha256.txt           identifies the extracted benchmark image
The first JSON records and raw logs are evidence. No Pi performance results
are fabricated in this package. Earlier Lab 6/7 means cannot substitute for
the final project's five-run medians, FNV hashes, or five-minute FPS run.

--skip-perf and --skip-video allow collecting phases separately, but status
clearly records missing evidence. Complete those phases before submission.
The package implements code and evidence collection, not a prewritten report
or personal reflection. Use real results for the 4-6 page report, thread
scaling graph, counter comparison, recommendation/tradeoffs, rejected idea,
and demonstration. Explain individual contributions and review AI-assisted
code before using it. A measured slowdown is a valid result.
LOCAL_VALIDATION.txt records development checks and their limits. The Pi
build and smoke run remain the real OpenCV and decoder verification gate.

REPOSITORY SETUP
The folder is ready to place in your course repository. To start a local
repository if needed, run git init, then git add main.cpp Makefile
run_project.py tests.py README.txt HYPOTHESES.txt .gitignore, and commit.
After measuring, add the formal results/run01 folder and the report and
reflection. The input video and compiled executable are ignored. Keep
complete raw logs. Do not submit smoke-only data as final evidence.

BACKUP AND TRANSFER
  tar -czf final_project_results.tar.gz main.cpp Makefile run_project.py tests.py README.txt HYPOTHESES.txt results
From Windows PowerShell:
  scp admin@gillardimaheshpi.local:~/sobel_final/final_project_results.tar.gz "$env:USERPROFILE\Desktop\School\CPE4420\final_project_results.tar.gz"

DEPENDENCY INSTALLATION IF NECESSARY
  sudo apt update
  sudo apt install -y build-essential pkg-config libopencv-dev linux-perf python3
Use the OS packages, as in the labs. The required VideoCapture decoder
thread option is available in the Pi's OpenCV 4.10. Save an actual Pi smoke
test before using full measurements. Local development without the OpenCV
development headers uses a test adapter and cannot verify real video I/O.
