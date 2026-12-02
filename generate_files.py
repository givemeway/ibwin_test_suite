import itertools
import os
import random
import secrets
import shutil

WORDS = [
    "alpha",
    "bravo",
    "charlie",
    "delta",
    "echo",
    "foxtrot",
    "golf",
    "hotel",
    "india",
    "juliett",
    "kilo",
    "lima",
    "mike",
    "november",
    "oscar",
    "papa",
    "quebec",
    "romeo",
    "sierra",
    "tango",
    "uniform",
    "victor",
    "whiskey",
    "xray",
    "yankee",
    "zulu",
    "data",
    "testing",
    "random",
    "stream",
    "buffer",
    "system",
]

GB = 1024 * 1024 * 1024  # Exact 1 GB in bytes (1,073,741,824)
CHUNK_SIZE = 64 * 1024 * 1024  # 64 MB chunk buffer for memory-safe large writes


def generate_random_sentence():
    length = random.randint(5, 12)
    words = [random.choice(WORDS) for _ in range(length)]
    return " ".join(words).capitalize() + ". "


def generate_files(
    num_files=10000,
    output_dir="generated_files_old",
    min_file_size=0,
    max_file_size=100,
):
    target_bytes = max_file_size * 1024
    try:
        os.makedirs(output_dir, exist_ok=True)
        print(
            f"Generating {num_files:,} files between {min_file_size} KB and {max_file_size} KB..."
        )

        for i in range(1, num_files + 1):
            file_path = os.path.join(output_dir, f"file_{i:05d}.bin")
            file_size = random.randint(1024 * min_file_size, target_bytes)
            with open(file_path, "wb") as f:
                buffer = secrets.token_bytes(target_bytes)
                f.write(buffer[:file_size])
            if i % 1000 == 0:
                print(f"Created {i:,} / {num_files:,} files")
        print(f"\nDone! All files generated in './{output_dir}'")

    except Exception as e:
        print("\n [Error]: ", e)


def generate_files_new(
    num_files=10000,
    output_dir="generated_files_old",
    min_file_size=0,
    max_file_size=100,
    num_subfolders=3,
    levels=1,
):
    target_bytes = max_file_size * 1024
    try:
        if os.path.exists(output_dir):
            shutil.rmtree(output_dir)

        target_dirs = [output_dir]

        if levels > 0 and num_subfolders > 0:
            for lvl in range(1, levels + 1):
                combinations = list(
                    itertools.product(range(1, num_subfolders + 1), repeat=lvl)
                )
                for combo in combinations:
                    path_parts = [output_dir] + [f"folder_{i:02d}" for i in combo]
                    target_dirs.append(os.path.join(*path_parts))

        for d in target_dirs:
            os.makedirs(d, exist_ok=True)

        print(
            f"Generating {num_files:,} files across {len(target_dirs):,} directories (including intermediate levels) "
            f"between {min_file_size} KB and {max_file_size} KB..."
        )

        num_dirs = len(target_dirs)
        files_per_dir = num_files // num_dirs
        remainder = num_files % num_dirs

        file_count = 0
        for dir_idx, d in enumerate(target_dirs):
            current_dir_files = files_per_dir + (1 if dir_idx < remainder else 0)

            for i in range(1, current_dir_files + 1):
                file_count += 1
                file_path = os.path.join(d, f"file_{file_count:05d}.bin")
                file_size = random.randint(1024 * min_file_size, target_bytes)
                with open(file_path, "wb") as f:
                    buffer = secrets.token_bytes(target_bytes)
                    f.write(buffer[:file_size])

                if file_count % 1000 == 0:
                    print(f"Created {file_count:,} / {num_files:,} files")

        print(
            f"\nDone! All files generated across intermediate and leaf folders in './{output_dir}'"
        )

    except Exception as e:
        print("\n [Error]: ", e)


def generate_files_safe(
    num_files=10000,
    output_dir="generated_files_safe",
    min_file_size=0,
    max_file_size=100,
    num_subfolders=3,
    levels=1,
):
    max_bytes = max_file_size * 1024
    min_bytes = min_file_size * 1024

    try:
        if os.path.exists(output_dir):
            print(f"Removing existing directory: {output_dir}")
            shutil.rmtree(output_dir)

        target_dirs = [output_dir]

        if levels > 0 and num_subfolders > 0:
            for lvl in range(1, levels + 1):
                combinations = itertools.product(
                    range(1, num_subfolders + 1), repeat=lvl
                )
                for combo in combinations:
                    path_parts = [output_dir] + [f"folder_{i:02d}" for i in combo]
                    target_dirs.append(os.path.join(*path_parts))

        for d in target_dirs:
            os.makedirs(d, exist_ok=True)

        print(
            f"Generating {num_files:,} files across {len(target_dirs):,} directories "
            f"({min_file_size} KB to {max_file_size} KB)..."
        )

        num_dirs = len(target_dirs)
        files_per_dir = num_files // num_dirs
        remainder = num_files % num_dirs

        master_buffer = secrets.token_bytes(max_bytes)

        file_count = 0
        for dir_idx, d in enumerate(target_dirs):
            current_dir_files = files_per_dir + (1 if dir_idx < remainder else 0)

            for _ in range(current_dir_files):
                file_count += 1
                file_path = os.path.join(d, f"file_{file_count:05d}.bin")
                file_size = random.randint(min_bytes, max_bytes)
                with open(file_path, "wb") as f:
                    f.write(master_buffer[:file_size])

                if file_count % 1000 == 0:
                    print(f"Created {file_count:,} / {num_files:,} files")

        print(f"\nDone! All files generated in './{output_dir}'")

    except Exception as e:
        print("\n[Error]:", e)


def _write_bytes_in_chunks(file_obj, total_bytes, is_zero=False):
    """Helper to write exact byte counts in memory-safe chunks."""
    if total_bytes <= 0:
        return

    buffer_size = min(total_bytes, CHUNK_SIZE)
    zero_buffer = b"\x00" * buffer_size if is_zero else None

    bytes_written = 0
    while bytes_written < total_bytes:
        remaining = total_bytes - bytes_written
        write_len = min(remaining, buffer_size)
        #file_obj.write(buffer[:write_len])
        if is_zero:
            file_obj.write(zero_buffer[:write_len])
        else:
            file_obj.write(secrets.token_bytes(write_len))
        bytes_written += write_len


def generate_vmdk_file(
    output_path="emulated_disk.vmdk",
    total_size_gb=5.0,
    num_zero_splits=2,
    total_zero_gb=1.0,
):
    """
    Generates a large binary file emulating a VMDK disk image, with active random
    data at the front and exact 8-bit zero (0x00) splits at the end.
    """
    try:
        total_bytes = int(total_size_gb * GB)
        total_zero_bytes = int(total_zero_gb * GB)

        if total_zero_bytes > total_bytes:
            raise ValueError("Total zero size cannot exceed total file size.")
        if num_zero_splits < 0:
            raise ValueError("Number of zero splits cannot be negative.")
        if num_zero_splits == 0 and total_zero_bytes > 0:
            raise ValueError("Cannot have > 0 zero GB when zero splits is 0.")

        total_data_bytes = total_bytes - total_zero_bytes

        if num_zero_splits > 0:
            base_zero = total_zero_bytes // num_zero_splits
            rem_zero = total_zero_bytes % num_zero_splits
            zero_segments = [
                base_zero + (1 if i < rem_zero else 0) for i in range(num_zero_splits)
            ]
        else:
            zero_segments = []

        parent_dir = os.path.dirname(output_path)
        if parent_dir:
            os.makedirs(parent_dir, exist_ok=True)

        print(f"\nGenerating VMDK file '{output_path}'...")
        print(f"Total Target Size : {total_bytes:,} bytes ({total_size_gb} GB)")
        print(f"Front Data Size   : {total_data_bytes:,} bytes")
        print(
            f"Trailing Zeros    : {total_zero_bytes:,} bytes ({total_zero_gb} GB across {num_zero_splits} splits)\n"
        )

        with open(output_path, "wb") as f:
            print(f"Writing Front Data Block ({total_data_bytes:,} bytes)...")
            _write_bytes_in_chunks(f, total_data_bytes, is_zero=False)

            for i, split_bytes in enumerate(zero_segments, start=1):
                print(
                    f"Writing Trailing Zero Split {i}/{num_zero_splits} ({split_bytes:,} bytes)..."
                )
                _write_bytes_in_chunks(f, split_bytes, is_zero=True)

        actual_size = os.path.getsize(output_path)
        print(f"\nDone! VMDK file created at: {output_path}")
        print(f"Verified Exact Size: {actual_size:,} bytes")

    except Exception as e:
        print("\n[Error]:", e)


if __name__ == "__main__":
    try:
        print("Select generation mode:")
        print("1. Multiple small files across folders (generate_files_safe)")
        print("2. Single VMDK emulation file with trailing zeros (generate_vmdk_file)")
        mode = input("Choice [1/2, default 1]: ").strip() or "1"

        if mode == "2":
            file_path = (
                input("Output File Path [default: emulated_disk.vmdk]: ").strip()
                or "emulated_disk.vmdk"
            )
            total_gb = float(input("Total File Size in GB (e.g., 5): ").strip())
            splits = int(input("Number of empty zero splits (e.g., 2): ").strip())

            if splits > 0:
                zero_gb = float(
                    input("Total GB of zeros across all splits (e.g., 1): ").strip()
                )
            else:
                zero_gb = 0.0

            generate_vmdk_file(file_path, total_gb, splits, zero_gb)

        else:
            creation_path = input("Creation Path : ").strip()
            total_files = int(input("No of files to create: ").strip())
            min_file_size = int(input("Min File Size in KB: ").strip())
            max_file_size = int(input("Max File Size in KB: ").strip())
            max_levels = int(input("Folder Levels: [default 0] : ").strip()) or 0
            max_folders = int(input("Number of folders: [default 0] : ").strip()) or 0
            generate_files_safe(
                total_files,
                creation_path,
                min_file_size,
                max_file_size,
                max_folders,
                max_levels,
            )

    except ValueError as ve:
        print(f"\n [Error]: Invalid numeric input ({ve})")

