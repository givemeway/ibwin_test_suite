from pathlib import Path
import subprocess
import os

timeout = 20


def read_args_and_extract_credentials(
    arg_file_path: Path,
) -> tuple[list[str], str | None, str | None]:
    cleaned_args = []
    password = None
    pvt_key = None

    with arg_file_path.open("r", encoding="utf8") as f:
        for line in f:
            stripped = line.strip()
            if not stripped:
                continue

            if stripped.startswith("--password-file="):
                val = stripped.split("=", 1)[1].strip()
                # If the value is a valid file path, read the secret from it; otherwise use it directly
                val_path = Path(val)
                if val_path.is_file():
                    password = val_path.read_text(encoding="utf-8").strip()
                else:
                    password = val

            elif stripped.startswith("--pvt-key="):
                val = stripped.split("=", 1)[1].strip()
                val_path = Path(val)
                if val_path.is_file():
                    pvt_key = val_path.read_text(encoding="utf-8").strip()
                else:
                    pvt_key = val
            else:
                cleaned_args.append(stripped)

    return cleaned_args, password, pvt_key


def create_arg_file(args: list[str], argFilePath: Path) -> None:
    print("args : ", args)
    with argFilePath.open("w", encoding="utf8") as f:
        for arg in args:
            f.write(f"{arg}\n")
        f.write("--acl\n")
        f.write("--encode")


def create_enc_file(enc_str: str, argFilePath: Path) -> None:
    with argFilePath.open("w", encoding="utf8") as f:
        f.write(enc_str)


def create_utf8_file(utf8FilePath: Path, argFilePath: str) -> None:
    with utf8FilePath.open("w", encoding="utf8") as f:
        f.write(f"--utf8-cmd={argFilePath}")


def create_cred_file(credFilePath: Path, enc_psd: str, enc_pk: str) -> None:
    # enc_psd$$$enc_pk
    with credFilePath.open("w", encoding="utf8") as f:
        f.write(f"{enc_psd}$$${enc_pk}")


def _encode_string(executable: str, text_to_encode: str) -> str | None:
    cred_args = [executable, f"--string-encode={text_to_encode}"]
    try:
        p = subprocess.run(
            cred_args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        if p.returncode != 0 or p.stderr:
            print("\n--- STDERR ---")
            print(p.stderr)
            return None

        parts = p.stdout.split("Encoded string=")
        if len(parts) > 1:
            return parts[1].strip("\n")
    except subprocess.TimeoutExpired:
        print(f"TIMEOUT after {timeout}s while encoding string.")
    except Exception as e:
        print(f"Exception during string encoding: {e}")
    return None


def convert_to_utf8_enc_cmd_from_file(
    input_args_file: str | Path,
    executable: str,
    enc_exe_path: str,
) -> list[str] | None:
    # 1. Read input args file, extract credentials, and clean the argument list
    input_file_path = Path(input_args_file)
    if not input_file_path.exists():
        print(f"Error: Input args file not found at {input_file_path}")
        return None

    args, password, pvt_key = read_args_and_extract_credentials(input_file_path)

    # Define paths for intermediate argument and UTF-8 files
    cwd = os.getcwd()
    argFilePath = Path(cwd).joinpath("args_enc.txt")
    utf8FilePath = Path(cwd).joinpath("args_enc_path.txt")

    # Write cleaned arguments plus required flags (--acl, --encode)
    create_arg_file(args, argFilePath)

    enc_exe = Path(cwd).joinpath(enc_exe_path)
    exe = Path(cwd).joinpath(executable)
    utf_arg = [str(enc_exe), str(argFilePath), "1"]

    enc_psd: str = ""
    enc_pk: str = ""

    # Encode private key if provided, else encode password or fallback
    target_pk_val = pvt_key if pvt_key is not None else password
    if target_pk_val:
        encoded_pk = _encode_string(str(exe), target_pk_val)
        if encoded_pk is not None:
            enc_pk = encoded_pk
        else:
            return None

    # Encode password if provided separately
    if password:
        encoded_psd = _encode_string(str(exe), password)
        if encoded_psd is not None:
            enc_psd = encoded_psd
        else:
            return None

    # Create credentials file if any credential exists
    if enc_psd or enc_pk:
        cwd = os.getcwd()
        credFilePath = Path(cwd).joinpath("args_enc.txt_.c9fd7dd")
        create_cred_file(credFilePath, enc_psd, enc_pk)

    # Process first encryption step via external encryption executable
    try:
        p = subprocess.run(
            utf_arg,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        if p.returncode != 0 or p.stderr:
            print("\n--- STDERR ---")
            print(p.stderr)
            return None

        parts = p.stdout.split("Encrypted Output:")
        if len(parts) > 1:
            enc_str = parts[1].strip("\n")
            create_enc_file(enc_str, argFilePath)
            create_utf8_file(utf8FilePath, str(argFilePath))
        else:
            print("Error: 'Encrypted Output:' not found in stdout.")
            return None

    except subprocess.TimeoutExpired:
        print(f"TIMEOUT after {timeout}s during first encryption step.")
        return None
    except Exception as e:
        print(f"Exception during first encryption step: {e}")
        return None

    # Process final UTF-8 wrapped encryption command using args_1.txt
    utf_arg = [str(enc_exe), str(utf8FilePath), "1"]
    try:
        p = subprocess.run(
            utf_arg,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        if p.returncode != 0 or p.stderr:
            print("\n--- STDERR ---")
            print(p.stderr)
            return None

        parts = p.stdout.split("Encrypted Output:")
        if len(parts) > 1:
            enc_cmd = parts[1].strip("\n")
            cmd = [str(exe), f"--cmd={enc_cmd}"]
            print(f"--cmd={enc_cmd}")
            return cmd
        else:
            print("Error: 'Encrypted Output:' not found in final step stdout.")
            return None

    except subprocess.TimeoutExpired:
        print(f"TIMEOUT after {timeout}s during final encryption step.")
        return None
    except Exception as e:
        print(f"Exception during final encryption step: {e}")
        return None


convert_to_utf8_enc_cmd_from_file(
    "args.txt",
    executable="idevsutil.exe",
    enc_exe_path="idevsutil_enc.exe",
)
