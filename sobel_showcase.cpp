#include <opencv2/core.hpp>
#include <opencv2/highgui.hpp>
#include <opencv2/imgcodecs.hpp>
#include <opencv2/videoio.hpp>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <condition_variable>
#include <csignal>
#include <cstdint>
#include <exception>
#include <functional>
#include <iomanip>
#include <iostream>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

using Clock = std::chrono::steady_clock;
static volatile std::sig_atomic_t stopped = 0;

struct Options {
    std::string mode = "image";
    std::string version = "persistent";
    std::string input;
    std::string output;
    int threads = 4;
    int iterations = 100;
    int frame = 300;
    int seconds = 300;
    bool display = false;
};

struct Region {
    int first;
    int end;
    std::vector<std::uint8_t> gray;
};

struct Difference {
    int maximum = 0;
    std::uint64_t pixels = 0;
    std::uint64_t boundary = 0;
    int firstRow = -1;
    int firstCol = -1;
};

// requests a clean stop between iterations or video frames
static void stopRun(int) {
    stopped = 1;
}

// returns elapsed wall clock time in milliseconds
static double milliseconds(Clock::time_point start, Clock::time_point end) {
    return std::chrono::duration<double, std::milli>(end - start).count();
}

// escapes a string for the json result printed after processing
static std::string quote(const std::string& value) {
    std::string result = "\"";
    for (unsigned char c : value) {
        if (c == '"' || c == '\\') { result += '\\'; result += static_cast<char>(c); }
        else if (c == '\n') result += "\\n";
        else if (c == '\r') result += "\\r";
        else if (c == '\t') result += "\\t";
        else if (c < 32) throw std::runtime_error("Control character in a text argument.");
        else result += static_cast<char>(c);
    }
    return result + '"';
}

// reads a complete integer within an allowed range
static int number(const std::string& text, int low, int high) {
    std::size_t used = 0;
    const long long value = std::stoll(text, &used);
    if (used != text.size() || value < low || value > high)
        throw std::runtime_error("Invalid numeric argument: " + text);
    return static_cast<int>(value);
}

// reads the operation, implementation, and runtime measurement settings
static Options readOptions(int argc, char* argv[]) {
    Options options;
    for (int i = 1; i < argc; ++i) {
        const std::string arg = argv[i];
        if (arg == "--self-test") { options.mode = "self-test"; continue; }
        if (arg == "--help") { options.mode = "help"; continue; }
        if (arg == "--display") { options.display = true; continue; }
        if (arg != "--mode" && arg != "--version" && arg != "--input" && arg != "--output" &&
            arg != "--threads" && arg != "--iterations" && arg != "--frame" && arg != "--seconds")
            throw std::runtime_error("Unknown option: " + arg);
        if (++i == argc) throw std::runtime_error("Missing value for " + arg);
        if (arg == "--mode") options.mode = argv[i];
        else if (arg == "--version") options.version = argv[i];
        else if (arg == "--input") options.input = argv[i];
        else if (arg == "--output") options.output = argv[i];
        else if (arg == "--threads") options.threads = number(argv[i], 1, 64);
        else if (arg == "--iterations") options.iterations = number(argv[i], 1, 100000000);
        else if (arg == "--frame") options.frame = number(argv[i], 0, 10000000);
        else options.seconds = number(argv[i], 1, 86400);
    }
    const std::vector<std::string> modes{"help", "self-test", "extract", "image", "check", "benchmark", "video"};
    if (std::find(modes.begin(), modes.end(), options.mode) == modes.end())
        throw std::runtime_error("Unknown mode.");
    if (options.mode == "help" || options.mode == "self-test") return options;
    if (options.display && options.mode != "video")
        throw std::runtime_error("--display requires --mode video.");
    if (options.input.empty()) throw std::runtime_error("Supply --input.");
    if (options.mode == "extract") {
        if (options.output.empty()) throw std::runtime_error("Extraction requires --output input.png.");
        return options;
    }
    if (options.version != "reference" && options.version != "buffered" &&
        options.version != "bands" && options.version != "persistent")
        throw std::runtime_error("Version must be reference, buffered, bands, or persistent.");
    if ((options.version == "reference" || options.version == "buffered") && options.threads != 1)
        throw std::runtime_error("Use --threads 1 for reference and buffered.");
    if ((options.mode == "image" || options.mode == "video") && options.output.empty())
        throw std::runtime_error("Supply --output edge.png for image or video mode.");
    if (options.mode == "benchmark" && !options.output.empty())
        throw std::runtime_error("Benchmark mode does not write output images. Use image mode separately.");
    return options;
}

// requires a color input with a complete sobel neighborhood
static void checkInput(const cv::Mat& frame) {
    if (frame.empty() || frame.type() != CV_8UC3 || frame.rows < 3 || frame.cols < 3)
        throw std::runtime_error("Expected a color image at least 3 x 3.");
}

// converts one bgr input row to grayscale with the existing floating point arithmetic
static void makeGray(const cv::Mat& frame, int row, std::uint8_t* output) {
    const cv::Vec3b* color = frame.ptr<cv::Vec3b>(row);
    for (int col = 0; col < frame.cols; ++col) {
        const double value = 0.2126 * color[col][2] + 0.7152 * color[col][1] + 0.0722 * color[col][0];
        output[col] = static_cast<std::uint8_t>(value + 0.5);
    }
}

// calculates one cropped sobel row with the exact square root and clipping
static void makeSobel(const std::uint8_t* above, const std::uint8_t* current,
                      const std::uint8_t* below, std::uint8_t* output, int width) {
    for (int col = 1; col < width - 1; ++col) {
        const int gx = -above[col - 1] + above[col + 1]
            - 2 * current[col - 1] + 2 * current[col + 1]
            - below[col - 1] + below[col + 1];
        const int gy = above[col - 1] + 2 * above[col] + above[col + 1]
            - below[col - 1] - 2 * below[col] - below[col + 1];
        const int value = static_cast<int>(std::sqrt(gx * gx + gy * gy));
        output[col - 1] = static_cast<std::uint8_t>(value > 255 ? 255 : value);
    }
}

// allocates nearly equal horizontal output regions and three private rows per region
static std::vector<Region> makeRegions(int width, int outputRows, int count) {
    std::vector<Region> regions;
    regions.reserve(count);
    for (int i = 0; i < count; ++i) {
        const int first = static_cast<int>(static_cast<long long>(outputRows) * i / count);
        const int end = static_cast<int>(static_cast<long long>(outputRows) * (i + 1) / count);
        regions.push_back({first, end, std::vector<std::uint8_t>(static_cast<std::size_t>(3) * width)});
    }
    return regions;
}

// streams both stages for one region and independently regenerates its halo rows
static void processRegion(const cv::Mat& frame, cv::Mat& output, Region& region) {
    if (region.first == region.end) return;
    const int width = frame.cols;
    std::uint8_t* above = region.gray.data();
    std::uint8_t* current = above + width;
    std::uint8_t* below = current + width;
    makeGray(frame, region.first, above);
    makeGray(frame, region.first + 1, current);
    makeGray(frame, region.first + 2, below);
    for (int row = region.first; row < region.end; ++row) {
        makeSobel(above, current, below, output.ptr<std::uint8_t>(row), width);
        if (row + 1 < region.end) {
            std::uint8_t* old = above;
            above = current;
            current = below;
            below = old;
            makeGray(frame, row + 3, below);
        }
    }
}

class Pool {
    std::vector<Region>& regions;
    std::vector<std::thread> workers;
    std::mutex mutex;
    std::condition_variable start;
    std::condition_variable done;
    const cv::Mat* frame = nullptr;
    cv::Mat* output = nullptr;
    std::uint64_t generation = 0;
    std::size_t finished = 0;
    bool stopping = false;
    std::exception_ptr failure;

    // waits for a new generation and processes the worker's own output region
    void work(std::size_t index) {
        std::uint64_t seen = 0;
        while (true) {
            std::unique_lock<std::mutex> lock(mutex);
            start.wait(lock, [&] { return stopping || generation != seen; });
            if (stopping) return;
            seen = generation;
            const cv::Mat* input = frame;
            cv::Mat* result = output;
            lock.unlock();
            std::exception_ptr error;
            try { processRegion(*input, *result, regions[index]); }
            catch (...) { error = std::current_exception(); }
            lock.lock();
            if (error && !failure) failure = error;
            ++finished;
            if (finished == workers.size()) done.notify_one();
        }
    }

public:
    // starts workers once and cleans up if thread creation fails partway through
    explicit Pool(std::vector<Region>& rows) : regions(rows) {
        workers.reserve(regions.size());
        try {
            for (std::size_t i = 0; i < regions.size(); ++i)
                workers.emplace_back(&Pool::work, this, i);
        } catch (...) {
            { std::lock_guard<std::mutex> lock(mutex); stopping = true; }
            start.notify_all();
            for (auto& worker : workers) if (worker.joinable()) worker.join();
            throw;
        }
    }

    Pool(const Pool&) = delete;
    Pool& operator=(const Pool&) = delete;

    // stops sleeping workers and joins them before their row buffers are destroyed
    ~Pool() {
        { std::lock_guard<std::mutex> lock(mutex); stopping = true; }
        start.notify_all();
        for (auto& worker : workers) worker.join();
    }

    // publishes a frame and waits until every worker has finished this generation
    void process(const cv::Mat& input, cv::Mat& result) {
        std::unique_lock<std::mutex> lock(mutex);
        frame = &input;
        output = &result;
        finished = 0;
        failure = nullptr;
        ++generation;
        start.notify_all();
        done.wait(lock, [&] { return finished == workers.size(); });
        if (failure) std::rethrow_exception(failure);
    }
};

class Engine {
    std::string version;
    int width;
    int height;
    std::vector<Region> regions;
    cv::Mat gray;
    std::vector<std::thread> workers;
    std::unique_ptr<Pool> pool;

public:
    // allocates reusable image buffers and optionally creates the persistent workers
    Engine(const std::string& name, int cols, int rows, int count)
        : version(name), width(cols), height(rows) {
        if (version == "buffered") gray = cv::Mat::zeros(height, width, CV_8UC1);
        else regions = makeRegions(width, height - 2, version == "reference" ? 1 : count);
        workers.reserve(count);
        if (version == "persistent") pool = std::make_unique<Pool>(regions);
    }

    Engine(const Engine&) = delete;
    Engine& operator=(const Engine&) = delete;

    // runs the selected dataflow and includes worker launch or coordination in each call
    void process(const cv::Mat& frame, cv::Mat& output) {
        if (version == "reference") processRegion(frame, output, regions[0]);
        else if (version == "buffered") {
            for (int row = 0; row < height; ++row) makeGray(frame, row, gray.ptr<std::uint8_t>(row));
            for (int row = 0; row < height - 2; ++row)
                makeSobel(gray.ptr<std::uint8_t>(row), gray.ptr<std::uint8_t>(row + 1),
                          gray.ptr<std::uint8_t>(row + 2), output.ptr<std::uint8_t>(row), width);
        } else if (version == "persistent") pool->process(frame, output);
        else {
            try {
                for (auto& region : regions)
                    workers.emplace_back(processRegion, std::cref(frame), std::ref(output), std::ref(region));
            } catch (...) {
                for (auto& worker : workers) if (worker.joinable()) worker.join();
                workers.clear();
                throw;
            }
            for (auto& worker : workers) worker.join();
            workers.clear();
        }
    }

    // returns logical intermediate grayscale storage without color or final output images
    std::uint64_t grayBytes() const {
        if (version == "buffered") return static_cast<std::uint64_t>(width) * height;
        return static_cast<std::uint64_t>(3) * width * regions.size();
    }

    // returns the number of grayscale pixels computed including redundant halo pixels
    std::uint64_t grayPixels() const {
        if (version == "buffered") return static_cast<std::uint64_t>(width) * height;
        std::uint64_t rows = 0;
        for (const auto& region : regions)
            if (region.first < region.end) rows += region.end - region.first + 2;
        return rows * width;
    }
};

// hashes only final output pixels in row major order using the required fnv one a constants
static std::uint64_t checksum(const cv::Mat& image) {
    if (image.type() != CV_8UC1) throw std::invalid_argument("checksum expects a CV_8UC1 image");
    std::uint64_t hash = 14695981039346656037ULL;
    constexpr std::uint64_t prime = 1099511628211ULL;
    for (int row = 0; row < image.rows; ++row) {
        const std::uint8_t* pixels = image.ptr<std::uint8_t>(row);
        for (int col = 0; col < image.cols; ++col) { hash ^= pixels[col]; hash *= prime; }
    }
    return hash;
}

// finds pixel differences and separately checks the rows adjacent to internal band boundaries
static Difference compare(const cv::Mat& expected, const cv::Mat& actual, int count) {
    Difference diff;
    for (int row = 0; row < expected.rows; ++row) {
        bool boundary = false;
        for (int i = 1; i < count; ++i) {
            const int split = static_cast<int>(static_cast<long long>(expected.rows) * i / count);
            if (split > 0 && split < expected.rows && (row == split || row + 1 == split)) boundary = true;
        }
        const auto* a = expected.ptr<std::uint8_t>(row);
        const auto* b = actual.ptr<std::uint8_t>(row);
        for (int col = 0; col < expected.cols; ++col) {
            const int value = std::abs(static_cast<int>(a[col]) - b[col]);
            diff.maximum = std::max(diff.maximum, value);
            if (value != 0) {
                ++diff.pixels;
                if (boundary) ++diff.boundary;
                if (diff.firstRow < 0) { diff.firstRow = row; diff.firstCol = col; }
            }
        }
    }
    return diff;
}

// computes an independent convolution oracle for synthetic correctness tests
static void slowReference(const cv::Mat& frame, cv::Mat& output) {
    cv::Mat gray(frame.rows, frame.cols, CV_8UC1);
    for (int row = 0; row < frame.rows; ++row)
        for (int col = 0; col < frame.cols; ++col) {
            const auto pixel = frame.ptr<cv::Vec3b>(row)[col];
            const double value = 0.2126 * pixel[2] + 0.7152 * pixel[1] + 0.0722 * pixel[0];
            gray.ptr<std::uint8_t>(row)[col] = static_cast<std::uint8_t>(value + 0.5);
        }
    const int x[3][3] = {{-1, 0, 1}, {-2, 0, 2}, {-1, 0, 1}};
    const int y[3][3] = {{1, 2, 1}, {0, 0, 0}, {-1, -2, -1}};
    for (int row = 1; row < frame.rows - 1; ++row)
        for (int col = 1; col < frame.cols - 1; ++col) {
            int gx = 0;
            int gy = 0;
            for (int dr = -1; dr <= 1; ++dr)
                for (int dc = -1; dc <= 1; ++dc) {
                    const int value = gray.ptr<std::uint8_t>(row + dr)[col + dc];
                    gx += x[dr + 1][dc + 1] * value;
                    gy += y[dr + 1][dc + 1] * value;
                }
            const int value = static_cast<int>(std::sqrt(gx * gx + gy * gy));
            output.ptr<std::uint8_t>(row - 1)[col - 1] = static_cast<std::uint8_t>(std::min(value, 255));
        }
}

// creates changing synthetic inputs with flat areas, edges, ramps, and varied colors
static void fillImage(cv::Mat& frame, int pattern, int repeat) {
    for (int row = 0; row < frame.rows; ++row)
        for (int col = 0; col < frame.cols; ++col) {
            auto& pixel = frame.ptr<cv::Vec3b>(row)[col];
            for (int channel = 0; channel < 3; ++channel) {
                int value = 0;
                if (pattern == 1) value = 255;
                else if (pattern == 2) value = col >= (frame.cols / 2) ? 255 : 0;
                else if (pattern == 3) value = row >= (frame.rows / 2) ? 255 : 0;
                else if (pattern == 4) value = (row * 7 + col * 5 + repeat * 13) % 256;
                else if (pattern == 5) value = (row * 47 + col * 29 + channel * 83 + row * col * 7 + repeat * 19) % 256;
                pixel[channel] = static_cast<std::uint8_t>(value);
            }
        }
}

// tests every version on padded images, uneven splits, changing frames, and empty bands
static void selfTest() {
    int tests = 0;
    { Engine unused("persistent", 5, 4, 8); }
    cv::Mat hashTest(1, 1, CV_8UC1);
    hashTest.ptr<std::uint8_t>(0)[0] = 0;
    if (checksum(hashTest) != 12638153115695167455ULL) throw std::runtime_error("FNV-1a test failed.");
    for (const auto& size : std::vector<std::pair<int, int>>{{3, 3}, {5, 4}, {7, 5}, {31, 19}, {43, 27}, {64, 35}}) {
        const int width = size.first;
        const int height = size.second;
        const std::size_t inputStep = static_cast<std::size_t>(width) * 3 + 17;
        const std::size_t outputStep = static_cast<std::size_t>(width - 2) + 13;
        std::vector<std::uint8_t> inputBytes(inputStep * height, 173);
        std::vector<std::uint8_t> outputBytes(outputStep * (height - 2), 173);
        cv::Mat input(height, width, CV_8UC3, inputBytes.data(), inputStep);
        cv::Mat output(height - 2, width - 2, CV_8UC1, outputBytes.data(), outputStep);
        cv::Mat expected(height - 2, width - 2, CV_8UC1);
        for (const auto& version : {"reference", "buffered", "bands", "persistent"}) {
            const std::vector<int> counts = (std::string(version) == "reference" || std::string(version) == "buffered")
                ? std::vector<int>{1} : std::vector<int>{1, 2, 3, 4, 8};
            for (int count : counts) {
                Engine engine(version, width, height, count);
                for (int repeat = 0; repeat < 18; ++repeat) {
                    fillImage(input, repeat % 6, repeat);
                    slowReference(input, expected);
                    engine.process(input, output);
                    const auto a = checksum(expected);
                    const auto b = checksum(output);
                    const auto diff = compare(expected, output, count);
                    if (a != b || diff.pixels != 0) throw std::runtime_error("Synthetic mismatch in " + std::string(version));
                    if (repeat < 6)
                        std::cout << "SELF_HASH " << version << ' ' << count << ' ' << width << 'x' << height
                                  << " pattern=" << repeat << " reference=" << a << " actual=" << b
                                  << " max_difference=" << diff.maximum << " differing_pixels=" << diff.pixels << " PASS\n";
                    for (int row = 0; row < height - 2; ++row)
                        for (std::size_t col = width - 2; col < outputStep; ++col)
                            if (outputBytes[row * outputStep + col] != 173)
                                throw std::runtime_error("Output row padding was overwritten.");
                    ++tests;
                }
                std::cout << "SELF_TEST " << version << ' ' << count << ' ' << width << 'x' << height << " PASS\n";
            }
        }
    }
    std::cout << "RESULT {\"mode\":\"self-test\",\"pass\":true,\"comparisons\":" << tests << "}\n";
}

// opens ffmpeg with one decoder thread to keep memory use bounded on the one gigabyte pi
static cv::VideoCapture openVideo(const std::string& input) {
    cv::VideoCapture video(input, cv::CAP_FFMPEG, {cv::CAP_PROP_N_THREADS, 1});
    if (!video.isOpened()) throw std::runtime_error("Cannot open input video with FFmpeg.");
    return video;
}

// saves one decoded frame before any repeated image benchmarks are started
static void extract(const Options& options) {
    auto video = openVideo(options.input);
    cv::Mat frame;
    for (int index = 0; index <= options.frame; ++index) {
        if (!video.read(frame) || frame.empty()) throw std::runtime_error("Video ended before the selected frame.");
        if (index > 0 && index % 50 == 0) std::cout << "Decoded frame " << index << '/' << options.frame << std::endl;
    }
    checkInput(frame);
    if (!cv::imwrite(options.output, frame)) throw std::runtime_error("Cannot save the extracted frame.");
    std::cout << "RESULT {\"mode\":\"extract\",\"width\":" << frame.cols << ",\"height\":" << frame.rows
              << ",\"frame\":" << options.frame << ",\"output\":" << quote(options.output) << "}\n";
}

// prints common configuration and data movement information as part of the final json record
static void printInfo(const Options& options, const cv::Mat& frame, const Engine& engine) {
    const auto pixels = static_cast<std::uint64_t>(frame.cols) * frame.rows;
    std::cout << "\"version\":" << quote(options.version) << ",\"threads\":" << options.threads
              << ",\"width\":" << frame.cols << ",\"height\":" << frame.rows
              << ",\"output_width\":" << frame.cols - 2 << ",\"output_height\":" << frame.rows - 2
              << ",\"gray_buffer_bytes\":" << engine.grayBytes()
              << ",\"gray_pixels_per_iteration\":" << engine.grayPixels()
              << ",\"halo_gray_pixels_per_iteration\":" << engine.grayPixels() - pixels
              << ",\"compiler\":" << quote(__VERSION__) << ",\"opencv\":" << quote(CV_VERSION);
}

// prevents the compiler from combining image stores across repeated processing calls
static void keepWork() {
    std::atomic_signal_fence(std::memory_order_seq_cst);
}

// processes a loaded image once or repeatedly and hashes output once after the timed loop
static int imageMode(const Options& options) {
    const cv::Mat frame = cv::imread(options.input, cv::IMREAD_COLOR);
    checkInput(frame);
    cv::Mat output = cv::Mat::zeros(frame.rows - 2, frame.cols - 2, CV_8UC1);
    Engine engine(options.version, frame.cols, frame.rows, options.threads);
    if (options.mode == "check") {
        cv::Mat expected = cv::Mat::zeros(frame.rows - 2, frame.cols - 2, CV_8UC1);
        Engine reference("reference", frame.cols, frame.rows, 1);
        reference.process(frame, expected);
        engine.process(frame, output);
        const auto a = checksum(expected);
        const auto b = checksum(output);
        const auto diff = compare(expected, output, options.threads);
        if (!options.output.empty() && !cv::imwrite(options.output, output)) throw std::runtime_error("Cannot save check output.");
        std::cout << "RESULT {\"mode\":\"check\",";
        printInfo(options, frame, engine);
        std::cout << ",\"reference_checksum\":" << quote(std::to_string(a))
                  << ",\"checksum\":" << quote(std::to_string(b)) << ",\"max_pixel_difference\":" << diff.maximum
                  << ",\"differing_pixels\":" << diff.pixels << ",\"boundary_differing_pixels\":" << diff.boundary
                  << ",\"first_differing_row\":" << diff.firstRow << ",\"first_differing_col\":" << diff.firstCol
                  << ",\"pass\":" << ((a == b && diff.pixels == 0) ? "true" : "false") << "}\n";
        return a == b && diff.pixels == 0 ? 0 : 1;
    }
    const int requested = options.mode == "benchmark" ? options.iterations : 1;
    int done = 0;
    const auto start = Clock::now();
    for (; done < requested && !stopped; ++done) {
        engine.process(frame, output);
        keepWork();
    }
    const auto end = Clock::now();
    const auto hash = checksum(output);
    if (options.mode == "image" && !cv::imwrite(options.output, output)) throw std::runtime_error("Cannot save output image.");
    const double elapsed = milliseconds(start, end);
    std::cout << "RESULT {\"mode\":" << quote(options.mode) << ',';
    printInfo(options, frame, engine);
    std::cout << ",\"iterations\":" << done << ",\"requested_iterations\":" << requested
              << ",\"elapsed_ms\":" << elapsed << ",\"ms_per_frame\":" << (done ? elapsed / done : 0)
              << ",\"checksum\":" << quote(std::to_string(hash))
              << ",\"complete\":" << (done == requested ? "true" : "false") << "}\n";
    return done == requested ? 0 : 2;
}

// runs the selected pipeline on actual video frames for the requested duration or until eof
static int videoMode(const Options& options) {
    auto video = openVideo(options.input);
    cv::Mat frame;
    if (!video.read(frame)) throw std::runtime_error("Cannot decode the first video frame.");
    checkInput(frame);
    const int width = frame.cols;
    const int height = frame.rows;
    cv::Mat output = cv::Mat::zeros(height - 2, width - 2, CV_8UC1);
    Engine engine(options.version, width, height, options.threads);
    for (int i = 0; i < 3; ++i) engine.process(frame, output);
    const char* window = "Sobel | Big Buck Bunny";
    if (options.display) {
        cv::namedWindow(window, cv::WINDOW_NORMAL);
        cv::resizeWindow(window, 960, 540);
    }
    std::uint64_t count = 0;
    double processing = 0;
    bool eof = false;
    cv::Mat next;
    const auto start = Clock::now();
    while (!stopped) {
        if (count != 0) {
            if (!video.read(next) || next.empty()) { eof = true; break; }
            frame = next;
        }
        if (frame.cols != width || frame.rows != height || frame.type() != CV_8UC3)
            throw std::runtime_error("Video dimensions or type changed.");
        const auto a = Clock::now();
        engine.process(frame, output);
        const auto b = Clock::now();
        processing += milliseconds(a, b);
        if (options.display) {
            cv::imshow(window, output);
            const int key = cv::waitKey(1);
            if (key == 27 || key == 'q' || key == 'Q') stopped = 1;
        }
        ++count;
        if (count % 50 == 0) std::cout << "VIDEO frames=" << count << " elapsed_seconds="
                                     << milliseconds(start, Clock::now()) / 1000 << std::endl;
        if (milliseconds(start, Clock::now()) >= options.seconds * 1000.0) break;
    }
    const double elapsed = milliseconds(start, Clock::now());
    const auto hash = checksum(output);
    cv::Mat expected = cv::Mat::zeros(height - 2, width - 2, CV_8UC1);
    Engine reference("reference", width, height, 1);
    reference.process(frame, expected);
    const auto diff = compare(expected, output, options.threads);
    const bool valid = diff.pixels == 0;
    if (options.display) cv::destroyWindow(window);
    if (!cv::imwrite(options.output, output)) throw std::runtime_error("Cannot save final video output.");
    const bool complete = !stopped && (eof || elapsed >= options.seconds * 1000.0);
    std::cout << "RESULT {\"mode\":\"video\",";
    printInfo(options, frame, engine);
    std::cout << ",\"frames\":" << count << ",\"wall_ms\":" << elapsed << ",\"processing_ms\":" << processing
              << ",\"processing_fps\":" << (processing > 0 ? count * 1000.0 / processing : 0)
              << ",\"end_to_end_fps\":" << (elapsed > 0 ? count * 1000.0 / elapsed : 0)
              << ",\"display_enabled\":" << (options.display ? "true" : "false");
    if (options.display)
        std::cout << ",\"display_fps\":" << (elapsed > 0 ? count * 1000.0 / elapsed : 0);
    std::cout << ",\"requested_seconds\":" << options.seconds << ",\"video_ended\":" << (eof ? "true" : "false")
              << ",\"last_frame_pass\":" << (valid ? "true" : "false")
              << ",\"checksum\":" << quote(std::to_string(hash))
              << ",\"complete\":" << (complete ? "true" : "false") << "}\n";
    if (options.display)
        std::cout << "Decode + grayscale + Sobel + display FPS: "
                  << std::setprecision(2) << (elapsed > 0 ? count * 1000.0 / elapsed : 0) << '\n';
    return valid && complete ? 0 : 2;
}

// runs the selected mode, with a desktop display only when requested
int main(int argc, char* argv[]) {
    try {
        const auto options = readOptions(argc, argv);
        std::cout << std::fixed << std::setprecision(9);
        cv::setNumThreads(1);
        std::signal(SIGINT, stopRun);
        std::signal(SIGTERM, stopRun);
        if (options.mode == "help") {
            std::cout << "Modes: extract, image, check, benchmark, video, self-test\n"
                      << "Versions: reference, buffered, bands, persistent\n"
                      << "Example: ./sobel_final --mode benchmark --input input.png --version persistent --threads 4 --iterations 100\n"
                      << "Use --output edge.png for image or video mode. Video uses --seconds 300 and accepts --display.\n";
            return 0;
        }
        if (options.mode == "self-test") { selfTest(); return 0; }
        if (options.mode == "extract") { extract(options); return 0; }
        if (options.mode == "video") return videoMode(options);
        return imageMode(options);
    } catch (const std::exception& error) {
        std::cerr << "Error: " << error.what() << '\n';
        return 1;
    }
}
