import csv
import importlib.util
import json
import math
import subprocess
import tempfile
from pathlib import Path


# calculates the assignment checksum independently of the c++ implementation
def fnv(data):
    value = 14695981039346656037
    for byte in data:
        value = ((value ^ byte) * 1099511628211) & ((1 << 64) - 1)
    return str(value)


# makes a color test image and computes grayscale and sobel with direct convolution
def make_case(width, height, seed):
    rgb = bytearray()
    gray = []
    for row in range(height):
        line = []
        for col in range(width):
            red, green, blue = [(row * 47 + col * 29 + channel * 83 + row * col * 7 + seed * 19) % 256
                                for channel in range(3)]
            rgb.extend([red, green, blue])
            line.append(int(0.2126 * red + 0.7152 * green + 0.0722 * blue + 0.5))
        gray.append(line)
    result = bytearray()
    kx = [[-1, 0, 1], [-2, 0, 2], [-1, 0, 1]]
    ky = [[-1, -2, -1], [0, 0, 0], [1, 2, 1]]
    for row in range(1, height - 1):
        for col in range(1, width - 1):
            gx = sum(gray[row + dr][col + dc] * kx[dr + 1][dc + 1]
                     for dr in range(-1, 2) for dc in range(-1, 2))
            gy = sum(gray[row + dr][col + dc] * ky[dr + 1][dc + 1]
                     for dr in range(-1, 2) for dc in range(-1, 2))
            result.append(min(255, int(math.sqrt(gx * gx + gy * gy))))
    return bytes(rgb), bytes(result)


# reads binary pgm pixels without dropping a leading whitespace-valued pixel
def read_pgm(path):
    data = path.read_bytes()
    position = 0
    tokens = []
    for _ in range(4):
        while True:
            while data[position] in b" \t\r\n":
                position += 1
            if data[position] != 35:
                break
            position = data.index(b"\n", position) + 1
        start = position
        while data[position] not in b" \t\r\n":
            position += 1
        tokens.append(data[start:position])
    if data[position:position + 2] == b"\r\n":
        position += 2
    else:
        position += 1
    assert tokens[0] == b"P5" and tokens[3] == b"255"
    pixels = data[position:]
    assert len(pixels) == int(tokens[1]) * int(tokens[2])
    return int(tokens[1]), int(tokens[2]), pixels


# invokes one program mode and extracts its json result
def invoke(args):
    result = subprocess.run(args, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    records = [json.loads(line[7:]) for line in result.stdout.splitlines() if line.startswith("RESULT ")]
    assert len(records) == 1
    return records[0]


# checks pixels, hashes, repeated calls, invalid arguments, and counter parsing
def main():
    root = Path(__file__).resolve().parent
    executable = root / "sobel_final"
    assert executable.is_file(), "Run make first."
    assert fnv(bytes([0])) == "12638153115695167455"
    assert invoke([str(executable), "--self-test"])["pass"]
    with tempfile.TemporaryDirectory(prefix="sobel_final_tests_") as temporary:
        folder = Path(temporary)
        for seed, (width, height) in enumerate([(3, 3), (11, 6), (19, 13), (32, 17)]):
            rgb, expected = make_case(width, height, seed)
            source = folder / "input.ppm"
            source.write_bytes(f"P6\n{width} {height}\n255\n".encode() + rgb)
            configs = [("reference", 1), ("buffered", 1)]
            configs += [(version, count) for version in ["bands", "persistent"] for count in [1, 2, 3, 4, 8]]
            for version, count in configs:
                output = folder / "edge.pgm"
                args = [str(executable), "--input", str(source), "--version", version, "--threads", str(count)]
                checked = invoke(args + ["--mode", "check", "--output", str(output)])
                assert checked["pass"] and checked["checksum"] == fnv(expected)
                assert read_pgm(output) == (width - 2, height - 2, expected)
                measured = invoke(args + ["--mode", "benchmark", "--iterations", "7"])
                assert measured["iterations"] == 7 and measured["checksum"] == fnv(expected)
                if version in {"bands", "persistent"}:
                    active = min(count, height - 2)
                    assert measured["gray_buffer_bytes"] == 3 * width * count
                    assert measured["gray_pixels_per_iteration"] == width * (height + 2 * (active - 1))
                if version == "reference":
                    assert measured["gray_buffer_bytes"] == 3 * width
                if version == "buffered":
                    assert measured["gray_buffer_bytes"] == width * height
            invalid = subprocess.run([str(executable), "--mode", "benchmark", "--input", str(source),
                                      "--version", "reference", "--threads", "2"], capture_output=True, text=True)
            assert invalid.returncode != 0
        spec = importlib.util.spec_from_file_location("runner", root / "run_project.py")
        runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runner)
        counters = folder / "perf.csv"
        counters.write_text("123;;cycles:u;12000;100.00;;;\n<not supported>;;cache-misses:u;0;100.00;;;\n")
        rows = runner.parse_counters(counters, "bands", 4, 1, "work", 10)
        assert rows[0]["count_per_frame"] == 12.3 and rows[0]["active_percent"] == 100
        assert rows[1]["count"] == "" and rows[1]["status"] == "<not supported>"
        data = [{"version": name, "threads": 1, "ms_per_frame": value, "gray_buffer_bytes": 3,
                 "gray_pixels_per_iteration": 9, "halo_gray_pixels_per_iteration": 0}
                for name, values in [("reference", [10, 12, 11, 9, 100]), ("persistent", [5, 6, 5, 4, 80])]
                for value in values]
        chosen = runner.summarize(folder, data, [("reference", 1), ("persistent", 1)], 10, True)
        assert chosen["median_ms_per_frame"] == 5 and chosen["speedup_vs_reference"] == 11 / 5
        summary = list(csv.DictReader((folder / "timing_summary.csv").open()))
        assert float(summary[0]["min_ms_per_frame"]) == 9 and float(summary[0]["max_ms_per_frame"]) == 100
    print("PASS: synthetic and independent pixel/hash tests, padded rows, persistent reuse, memory accounting, CLI checks, and summary calculations.")


if __name__ == "__main__":
    main()
