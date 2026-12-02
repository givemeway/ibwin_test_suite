from __future__ import annotations
import concurrent.futures
import threading
import csv
import json
import os
import re
import shutil
import time
import random

from dataclasses import asdict
from pathlib import Path
from typing import Any

from ..core.idevsutil import IdevsUtil
from ..db import FileTreeDatabase
from ..models import ChunkInfo, Result
from ..utils import (
    add_split_files_metadata,
    add_split_files_with_session,
    cbt_split_file,
    copy_minfo,
    copy_tmp_dump,
    create_test_file,
    extract_split_received_metadata,
    get_all_files_from_list,
    get_splits_and_blocks_to_modify,
    info,
    insert_data,
    log_to_file,
    mutate_cbt_files,
    mutate_files,
    prepare_filelist_for_empty_split,
    print_cbt_info_considered,
    remove_data,
    replace_data,
    replace_data_for_cbt,
    sha256,
    split_file,
    split_restore_create_config_xml_file,
    split_restore_create_split_restore_file,
    toPosix,
    toWin,
    PathMetadata,
    update_version_info,
)

SPLIT_SIZE = 1024 * 1024 * 512
BLOCK_SIZE = 1024 * 32
BLOCKS_IN_SPLIT = SPLIT_SIZE // BLOCK_SIZE
TOTAL_VERSIONS = 5
SPLIT_COUNT = 7
TOTAL_RUNS = 1
RETRY_ATTEMPTS = 100
FILES_IN_WORKER = 1000
MAX_WORKERS = 1
EMPTY_SPLIT_COUNT = 2


class Regression:
    def __init__(
        self,
        tool: IdevsUtil,
        root: Path,
        size_mb: int,
        db: FileTreeDatabase | None = None,
        filename="sandeep.txt",
        label="",
    ):
        self.tool = tool
        self.root = root
        self.size_mb = size_mb
        self.filename = filename
        self.label = label if label != "" else root.name

        self.tls_value = self.tool.env.use_tls
        self.port_value = self.tool.env.port
        self.executable = self.tool.build.executable

        self.source = root / "source"
        self.split_source = root / "split_source"
        self.cbt_source = root / "cbt_source"

        self.lists = root / "filelists"
        self.split_lists = root / "split_lists"
        self.cbt_lists = root / "cbt_lists"

        self.snapshots = root / "snapshots"
        self.split_snapshots = root / "split_snapshots"
        self.cbt_snapshots = root / "cbt_snapshots"

        self.restored = root / "restored"
        self.split_restored = root / "split_restored"
        self.cbt_restored = root / "cbt_restored"

        self.chunk_size = FILES_IN_WORKER
        self.total_workers = MAX_WORKERS
        self.lock = threading.Lock()
        self.cooldown_seconds = 2

        for d in (
            self.source.parent,
            self.lists,
            self.snapshots,
            self.restored,
            self.split_source.parent,
            self.split_lists,
            self.split_snapshots,
            self.split_restored,
            self.cbt_source,
            self.cbt_lists,
            self.cbt_restored,
            self.cbt_snapshots,
        ):
            d.mkdir(parents=True, exist_ok=True)

        self.results = []
        self.filesInfo = []
        self.files: list[Path] = []
        self.db = db
        self.updater_binary = Path(self.tool.build.working_dir).parent.joinpath(
            "UPDATER", "src", "idevsupdate"
        )
        self.split_bkp_path = "/home/sandeep/split_backup_files/"
        self.split_bkp_syntax_path = "/home/sandeep/split_filelist.txt"
        self.split_rs_path = "/home/sandeep/split_restore"

    def add(
        self,
        tid,
        desc,
        status,
        expected,
        actual,
        build,
        details="",
        duration="",
        retry="0",
    ):
        self.results.append(
            Result(
                tid,
                desc,
                status,
                expected,
                actual,
                build,
                details,
                duration=duration,
                retry=retry,
            )
        )
        print(f"[{status}] {tid} - {desc}")

    def add_file(self, name, checksum, size, mdt):
        self.filesInfo.append(
            ChunkInfo(name=name, checksum=checksum, mdt=mdt, size=size)
        )

    def _create_bucket(self, isSuiteRunning) -> dict[str, str] | str:
        retry_attempts = RETRY_ATTEMPTS

        for attempt in range(1, retry_attempts + 1):
            print("#" * 90)
            print(f"creating bucket (attempt {attempt}/{retry_attempts})")
            print("#" * 90)

            out = self.tool.create_bucket(isSuiteRunning)
            print("bucket created : ", out["stdout"])
            print("-" * 90)

            pattern = r'device_id="([^"]*)"'
            pattern2 = r'server_root="([^"]*)"'
            uid = re.findall(pattern, out["stdout"])
            server_root = re.findall(pattern2, out["stdout"])

            if uid and server_root:
                deviceid = "5c0b" + uid[0].strip() + "4b5z"
                compid = server_root[0].strip()
                print("deviceid: ", deviceid)
                print("compid: ", compid)
                return {"device_id": deviceid, "server_root": compid}
            else:
                print("unable to retrieve device id. retrying...")

        raise ValueError("Unable to Create Bucket Exiting...")

    # def _create_bucket(self, isSuiteRunning) -> dict[str, str] | str:
    #     status = "FAIL"
    #     retry_attempts = RETRY_ATTEMPTS
    #     while status == "FAIL":
    #         print("#" * 90)
    #         print("Creating Bucket")
    #         print("#" * 90)
    #         out = self.tool.create_bucket(isSuiteRunning)
    #         print("Bucket Created : ", out["stdout"])
    #         print("-" * 90)
    #         pattern = r'device_id="([^"]*)"'
    #         pattern2 = r'server_root="([^"]*)"'
    #         uid = re.findall(pattern, out["stdout"])
    #         server_root = re.findall(pattern2, out["stdout"])
    #         deviceID = ""
    #         compID = ""
    #         if uid and server_root:
    #             deviceID = "5c0b" + uid[0].strip() + "4b5z"
    #             compID = server_root[0].strip()
    #             print("DeviceID: ", deviceID)
    #             print("COMPID: ", compID)
    #             return {"device_id": deviceID, "server_root": compID}
    #         else:
    #             print("Unable to retrieve device ID Retrying...")
    #             retry_attempts -= 1
    #         if retry_attempts == 0:
    #             raise ValueError("Unable to Create Bucket Exiting...")

    def _validate_test_backup(
        self,
        testFilesPath: str,
        testFiles: list[str],
    ):
        print("TEST Backup Complete. Validating Output :", testFilesPath)
        r = self.tool.auth_list(True, remotePath=testFilesPath)
        pattern = r'fname="([^"]*)"'
        itemsFound = re.findall(pattern, r["stdout"])

        if r["return_code"] != 0:
            self.add(
                "SANITY-BACKUP",
                f"Full Backup - {len(testFiles)} files",
                "FAIL",
                "Return code 0",
                str(r["return_code"]),
                r["stderr"],
                f"Build: {self.build.name}",
                r["duration"],
            )
            return False
        else:
            bk_files = set()
            for item in testFiles:
                p = self.run_dir.joinpath("testbackup", item.strip())
                bk_files.add(str(p).strip())

            for i, item in enumerate(itemsFound):
                data = str(item)
                # `!@#$%^&    *()_+=-|;:\'         "?,<   .>
                # `!@#$%^&amp;*()_+=-|;:&apos;&quot;?,&lt;.&gt;
                # `!@#$%^&    *()_+=-|;:'\     "         ?,<.>,
                data = data.replace("&amp;", "&")
                data = data.replace("&apos;", "'")
                data = data.replace("&quot;", '"')
                data = data.replace("&lt;", "<")
                data = data.replace("&gt;", ">")
                p = self.run_dir.joinpath("testbackup", data.strip())
                try:
                    bk_files.remove(str(p))
                except:
                    print("Key not found: ", p)
            self.add(
                "SANITY-BACKUP",
                f"Full Backup - {len(testFiles)} files",
                f"{'PASS' if len(bk_files) == 0 else 'FAIL'}",
                "Return code 0",
                str(r["return_code"]),
                r["stderr"],
                f"Build: {self.build.name}",
                r["duration"],
            )
        # self.finish()

    def _backup(self, isSuiteRunning, filesToCreate: list[str] = []):
        if len(filesToCreate) > 0:
            deviceID = self._create_bucket(isSuiteRunning)
            if deviceID != "":
                self.tool.env.device_id = deviceID
            self._validate_test_backup(self.source, filesToCreate)
        else:
            return

    def toggle_tls(self, use_tls: bool):
        if use_tls:
            self.tool.env.port = 8443
            self.tool.build.executable = self.executable + "_tls"
        else:
            self.tool.env.port = 443
            self.tool.build.executable = self.executable + "_no_tls"

    def reset_tls(self):
        self.tool.env.use_tls = self.tls_value
        self.tool.env.port = self.port_value
        self.tool.build.executable = self.executable

    def reset_port_executable(self):
        pass

    def process_batch(
        self,
        idx: int,
        chunk: list[str],
        link_folder_path: Path,
        use_tls: bool,
        run: int,
    ):
        link_backup_list = str(link_folder_path.joinpath(f"chunk_{idx}"))

        # db: FileTreeDatabase = FileTreeDatabase()

        with Path(link_backup_list).open("w", encoding="utf-8") as f:
            for file in chunk:
                f.writelines(file.strip() + "\n")

        # with self.lock:
        #     meta = PathMetadata()
        #     deviceID = ""
        #     compID = ""
        #     if status == "PASS":
        #         for file in chunk:
        #             abs_path = Path(backup_loc).joinpath(str(file).lstrip("/"))
        #             self.update_versioned_files_in_db(
        #                 v=1,
        #                 meta=meta,
        #                 file=abs_path,
        #                 deviceID=deviceID,
        #                 compID=compID,
        #                 is_relative=True,
        #                 relPath=str(file),
        #                 db=db,
        #             )
        #         if db is not None:
        #             db.close()

        args = []
        args.append("--xml-output")
        args.append("--type")
        args.append("--add-progress")
        args.append(f"--files-from={link_backup_list}")
        args.append("/")
        backup_loc = f"/with_tls_run_{run}/"
        backup_name = "with_tls"
        tc_name = f"BACKUP-WITH-TLS-{run}"
        desc = f"Backup-with-tls-chunk-{idx}-run-{run}"
        if not use_tls:
            backup_loc = f"/without_tls_run_{run}/"
            backup_name = "without_tls"
            tc_name = f"BACKUP-WITHOUT-TLS-{run}"
            desc = f"Backup-without-tls-chunk-{idx}-run-{run}"

        args.append(self.tool.remote(backup_loc))

        status = "FAIL"
        retry_attempts = RETRY_ATTEMPTS
        retry = 0
        while status == "FAIL":
            r = self.tool.run(
                args, f"{backup_name}_backup_chunk_{idx}_run_{run}_try_{retry}"
            )
            status = "FAIL"
            if r is not None:
                status = "PASS" if int(r["return_code"]) == 0 else "FAIL"
            if status == "FAIL" and retry_attempts > 0:
                print(f"Retrying the chunk {idx}...")
                retry_attempts -= 1
                retry += 1
                continue
            self.add(
                tid=tc_name,
                desc=desc,
                status=status,
                expected="",
                actual="",
                build=self.tool.build.name,
                details=f"Chunk {idx} | Run {run} | Retries : {retry}",
                duration=r.get("duration") if r is not None else "0",
                retry=str(retry),
            )
            break

        return status == "PASS"

        # time.sleep(1)
        # r = self.tool.run(args, f"{backup_name}_sync_chk_backup_chunk_{idx}_run_{run}")
        #
        # with self.lock:
        #     if r["return_code"] != 0:
        #         self.add(
        #             tid=tc_name,
        #             desc=desc,
        #             status=status,
        #             expected="",
        #             actual="",
        #             build=self.tool.build.name,
        #             details="",
        #             duration=r["duration"],
        #         )

        # time.sleep(1)
        # r = self.tool.run(args=args, name=f"backup_chunk_{idx}_run_{run}")
        #

    def parallel_backup(
        self,
        link_file_path: Path,
        isSuiteRunning: bool = False,
        create_report: bool = False,
        use_tls: bool = True,
        run: int = 1,
    ):

        link_file_paths: list[str] = []
        link_folder_path: Path
        fl = link_file_path

        with fl.open("r", encoding="utf-8") as f:
            link_file_paths = [line.strip("\n") for line in f if line.strip()]

        formatted_list = list(link_file_paths)

        try:
            link_folder_path = self.root.joinpath("chunk_file_list")
            if not link_folder_path.exists():
                link_folder_path.mkdir(exist_ok=True, parents=True)
        except Exception as e:
            print("Error: ", e)
            return

        chunks = [
            formatted_list[i : i + self.chunk_size]
            for i in range(0, len(formatted_list), self.chunk_size)
        ]

        self.workers = min(self.total_workers, len(chunks))

        for wave_start in range(0, len(chunks), self.workers):
            wave_chunks = chunks[wave_start : wave_start + self.workers]
            print(
                f"\n--- Starting Wave: Batches {wave_start + 1} to {wave_start + len(wave_chunks)} ---"
            )
            success = True
            # run up to chunks concurrently
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=len(wave_chunks)
            ) as executor:
                future_to_idx = {}
                for offset, chunk in enumerate(wave_chunks):
                    idx = wave_start + offset + 1
                    future = executor.submit(
                        self.process_batch,
                        idx,
                        chunk,
                        link_folder_path,
                        use_tls,
                        run,
                    )
                    future_to_idx[future] = idx

                # Wait for all concurrent chunks to finish before moving on to next batch of  chunks
                for future in concurrent.futures.as_completed(future_to_idx):
                    res = future.result()
                    if res is False:
                        success = False

            if not success:
                print(f"Batch {wave_start + 1} failed..")
                # return False

            # sleep for few seconds before sending next set of chunk batches
            if wave_start + self.workers < len(chunks):
                print(
                    f"Wave complete. Cooling down for {self.cooldown_seconds} seconds before the next concurrent chunk batch..."
                )
            time.sleep(self.cooldown_seconds)

        # if create_report or not isSuiteRunning:
        #     self.finish()

    def backup_stat(self, compID, deviceID, use_tls):
        paths = get_all_files_from_list(list_file_path=Path(self.tool.env.fileListPath))
        fl = self.root / "filelist.txt"
        with fl.open("w", encoding="utf-8") as f:
            for file in paths:
                f.writelines(str(file) + "\n")

        for i in range(1, TOTAL_RUNS + 1):
            start = time.perf_counter()

            self.parallel_backup(link_file_path=fl, use_tls=use_tls, run=i)

            elapsed = time.perf_counter() - start

            passed = sum(r.status == "PASS" for r in self.results)
            failed = sum(r.status == "FAIL" for r in self.results)

            retries = sum(int(r.retry) for r in self.results)

            self.add(
                tid=f"BACKUP-RESULT-RUN-{i}",
                desc=f"PASS = {passed} | FAIL = {failed} | retries = {retries}",
                status="RESULT",
                expected=passed + failed,
                actual=passed,
                build="",
                details="",
                duration=f"{elapsed:02f}",
            )
            name = f"no_tls_run_{i}"
            if int(self.tool.env.use_tls):
                name = f"tls_run_{i}"
            self.finish(name)

        # meta = PathMetadata()

        # for i in range(1, TOTAL_RUNS + 1):
        #     fl = self.tool.env.fileListPath
        #     args = []
        #     args.append("--xml-output")
        #     args.append("--type")
        #     # args.append("--add-progress")
        #     args.append(f"--files-from={fl}")
        #     args.append("/")
        #     backup_loc = f"/with_tls_run_{i}/"
        #     backup_name = "with_tls"
        #     tc_name = "BACKUP-WITH-TLS"
        #     desc = f"Backup-with-tls-run-{i}"
        #     if not use_tls:
        #         backup_loc = f"/without_tls_run_{i}/"
        #         backup_name = "without_tls"
        #         tc_name = "BACKUP-WITHOUT-TLS"
        #         desc = f"Backup-without-tls-run-{i}"
        #
        #     args.append(self.tool.remote(backup_loc))
        #
        #     r = self.tool.run(args, f"{backup_name}_backup_{i}")
        #
        #     if r is not None:
        #         status = "PASS" if int(r["return_code"]) == 0 else "FAIL"
        #
        #         if status == "PASS":
        #             for file in paths:
        #                 abs_path = Path(backup_loc).joinpath(str(file).lstrip("/"))
        #                 print("Abs_path: ", abs_path)
        #                 self.update_versioned_files_in_db(
        #                     v=1,
        #                     meta=meta,
        #                     file=abs_path,
        #                     deviceID=deviceID,
        #                     compID=compID,
        #                     is_relative=True,
        #                     relPath=str(file),
        #                 )
        #
        #         self.add(
        #             tid=tc_name,
        #             desc=desc,
        #             status=status,
        #             expected="",
        #             actual="",
        #             build=self.tool.build.name,
        #             details="",
        #             duration=r["duration"],
        #         )

    def _copy_snapshot(
        self, v: int, files: list[Path], files_source: Path, files_snapshot: Path
    ):
        try:
            for file in files:
                absPath = str(file.parent)
                # source = str(self.source)
                source = str(files_source)
                if os.name == "nt":
                    absPath = toPosix(file.parent)
                    # source = toPosix(self.source)
                    source = toPosix(files_source)

                rel = absPath.split(source)[1].lstrip("/")
                filePath: Path
                snapshot: Path
                if rel == "":
                    # snapshot = self.snapshots
                    snapshot = files_snapshot
                    versioned = file.name + f"_V{v:03d}"
                    # filePath = self.snapshots / versioned
                    filePath = files_snapshot / versioned

                else:
                    # snapshot = self.snapshots / rel
                    snapshot = files_snapshot / rel

                    versioned = file.name + f"_V{v:03d}"
                    filePath = snapshot / versioned

                if not Path.exists(snapshot):
                    snapshot.mkdir(parents=True, exist_ok=True)
                info_path = str(filePath) + "_info"
                info_path = Path(info_path)
                stat = info(file)
                with info_path.open("w", encoding="utf-8") as f:
                    f.write("size=" + str(stat["size"]) + "\n")
                    f.write("mdt=" + str(int(stat["mdt"])) + "\n")
                    f.write("ver=" + str(v) + "\n")
                    f.write("checksum=" + stat["sha256"] + "\n")
                # shutil.copy2(file, filePath)

        except Exception as e:
            print("_copy_snapshot: ", e)

    def backup(self, v, files: list[Path] = [], use_tls: bool = True):

        tls_name = "tls"
        if not use_tls:
            tls_name = "no_tls"
        fl = self.lists / f"{tls_name}_backup_V{v:03d}.txt"

        with open(str(fl), "w", encoding="utf-8") as f:
            for file in files:
                f.writelines(str(file) + "\n")

        r = self.tool.upload(
            fl,
            f"{tls_name}_backup_V{v:03d}",
            label=self.label,
        )
        if r is None:
            return False

        tc_name = f"{tls_name}_REGULAR-FILE-BACKUP"
        desc = f"{'Incremental' if v > 1 else 'FULL'} - backup -  IBVER{v:03d}"
        if r["return_code"] != 0:
            self.add(
                tc_name,
                desc,
                "FAIL",
                "Return code 0",
                str(r["return_code"]),
                r["stderr"],
                f"Build: {self.tool.build.name}",
                r["duration"],
            )
            return False

        self._copy_snapshot(
            v=v, files=files, files_source=self.source, files_snapshot=self.snapshots
        )

        self.add(
            tc_name,
            desc,
            "PASS",
            "Backup succeeded",
            f"Return code 0; {r['duration']:.2f}s",
            f"Build: {self.tool.build.name}",
            r["duration"],
        )
        return r

    def validate_restore(
        self,
        dest: Path,
        uploadedFiles: list[Path],
        v,
        isRegularFile: int = 1,
        original_files_dict: dict[str, Any] = {},
        isCBT: bool = False,
        duration: str = "",
        use_tls: bool = True,
    ):
        restored: list[Path] = []

        for root, _, files in os.walk(str(dest)):
            for filename in files:
                file_path = Path(root).joinpath(filename)
                file = Path(root).joinpath(filename)
                if os.name == "nt":
                    file_path = toPosix(file_path)
                if isinstance(file_path, str):
                    file_path = Path(file_path)
                if not bool(isRegularFile):
                    ext = file.suffix
                    if (
                        file.is_file()
                        and not str(file).endswith("_config.xml")
                        and ext != ""
                        and len(ext.split("_")) < 2
                    ):
                        file_path = Path(file)
                        restored.append(file_path)
                else:
                    restored.append(file_path)

        count = 0
        files_dict = {}
        stats = {}
        meta = PathMetadata()
        for uf in uploadedFiles:
            p = str(uf).split(f"_V{v:03d}")[0]
            parent = uf.parent

            if os.name == "nt":
                parent = Path(meta.fix_windows_path(path=str(parent)))

            relPath = str(parent.relative_to(self.root))
            parts = relPath.split("/")[1:]
            if os.name == "nt":
                parts = relPath.split("\\")[1:]
            temp_path = ""

            if bool(isRegularFile):
                temp_path = "source" + "/" + "/".join(parts)
                if os.name == "nt":
                    temp_path = "source" + "\\" + "\\".join(parts)
            elif isCBT:
                temp_path = "cbt_source" + "/" + "/".join(parts)
                if os.name == "nt":
                    temp_path = "cbt_source" + "\\" + "\\".join(parts)
            else:
                temp_path = "split_source" + "/" + "/".join(parts)
                if os.name == "nt":
                    temp_path = "split_source" + "\\" + "\\".join(parts)

            path = Path(str(self.root)).joinpath(temp_path, uf.name)
            file = uf
            if os.name == "nt":
                file = toWin(str(file))
                p = toPosix(Path(p))
                parts = Path(p).as_posix().split("/")
                p = "/".join(parts[1:])

            info_p = str(file) + "_info"
            info_path = Path(info_p)
            stat = {}
            with info_path.open("r", encoding="utf-8") as f:
                data = f.read()
                lines = [line.strip() for line in data.splitlines() if line.strip()]
                for line in lines:
                    parts = line.split("=")
                    key = parts[0]
                    val = parts[1]
                    stat[key] = val
                    if key == "size" or key == "mdt" or key == "ver":
                        val = int(val)
            stats[p] = stat
            if str(path) in files_dict:
                files_dict[str(path)].append(stat)
            else:
                files_dict[str(path)] = []
                files_dict[str(path)].append(stat)

        for rf in restored:
            parent = rf.parent
            if os.name == "nt":
                parent = Path(meta.fix_windows_path(path=str(parent)))

            relPath = parent.relative_to(dest)
            path = "/" + str(relPath) + "/" + rf.name + f"_V{v:03d}"
            if os.name == "nt":
                relPath = Path(meta.fix_windows_path("\\" + str(relPath)))
                path = relPath.joinpath(rf.name + f"_V{v:03d}")
                # path = "\\" + str(relPath) + "\\" + rf.name + f"_V{v:03d}"

            # path = rf.parent / (rf.name + f"_V{v:03d}")

            key = str(path)
            if key in files_dict:
                files_dict[key].append(rf)
            else:
                files_dict[key] = []
                files_dict[key].append(rf)

        match_count = 0
        for val in files_dict.values():
            try:
                expected = val[0]
                actual = val[1]
                if os.name == "nt":
                    expected_parts = str(expected).split(":")
                    actual_parts = str(actual).split(":")
                    if len(expected_parts) == 1:
                        expected = toWin(str(expected))
                    if len(actual_parts) == 1:
                        actual = toWin(str(actual))
                # if os.name == "nt":
                #     expected = toWin(str(expected))
                #     actual = toWin(str(actual))

                # eh, ah = sha256(expected), sha256(actual)
                # es, ass = expected.stat().st_size, actual.stat().st_size

                eh, ah = expected["checksum"], sha256(actual)
                es, ass = int(expected["size"]), actual.stat().st_size
                ok = eh == ah and es == ass

                if ok:
                    count = count + 1
                    match_count += 1
                os.unlink(str(actual))
                if isCBT or not bool(isRegularFile):
                    for p in actual.parent.rglob("*_[0-9][0-9][0-9][0-9]"):
                        if p.is_file():
                            os.unlink(str(p))
            except Exception as e:
                print("ERROR IN Restore validation: ", e)

        tls_name = "tls"
        if not use_tls:
            tls_name = "no_tls"

        tc_name = f"{tls_name}_REGULARFILE-RESTORE-VALIDATION"
        if isCBT:
            tc_name = f"{tls_name}_CBT-RESTORE-VALIDATION"
        if bool(isRegularFile):
            tc_name = f"{tls_name}_SPLIT-RESTORE-VALIDATION"

        self.add(
            tc_name,
            f"Restore Integrity Verification-IBVER{v:03d}",
            "PASS" if count == len(uploadedFiles) else "FAIL",
            f"Uploaded Count -{len(uploadedFiles)}",
            f"Integrity Matched - {match_count}",
            f"Build: {self.tool.build.name}",
            duration,
        )

        return stats

    def restore_version(
        self, v, files: list[Path], isBuildSame=True, use_tls: bool = True
    ):

        # <source path>_IBVER001, <source path>_IBVER002, ...
        tls_name = "tls"
        if not use_tls:
            tls_name = "no_tls"

        fl = self.lists / f"{tls_name}_restore_V{v:03d}.txt"

        with open(str(fl), "w", encoding="utf-8") as f:
            for file in files:
                posix_path = Path(file).as_posix()
                if os.name == "nt":
                    posix_path = str(toPosix(Path(file)))
                versioned = f"{posix_path}_IBVER{v:03d}"
                f.write(versioned + "\n")

        dest = self.restored / f"V{v:03d}"

        dest.mkdir(parents=True, exist_ok=True)
        r = self.tool.restore(fl, dest, f"{tls_name}_restore_V{v:03d}", isBuildSame)
        if r is not None:
            status = "PASS" if r["return_code"] == 0 else "FAIL"
            self.add(
                tid=f"{tls_name}_REGULAR-FILE-RESTORE",
                desc=f"Regular File Restore - IBVER{v:3d}",
                status=status,
                expected="-",
                actual="-",
                build=f"{self.tool.build.name}",
                details="",
                duration=r["duration"],
            )

        snapFiles: list[Path] = []

        for file in files:
            source: str = ""
            absPath: str = ""
            relPath: str = ""
            if os.name == "nt":
                source = toPosix(self.source)
                absPath = toPosix(file.parent)
            else:
                source = str(self.source)
                absPath = str(file.parent)
            relPath = absPath.split(source)[1].lstrip("/")
            versioned = ""
            if relPath == "":
                versioned = file.name + f"_V{v:03d}"
            else:
                versioned = relPath + "/" + file.name + f"_V{v:03d}"
            snap = self.snapshots / versioned
            if os.name == "nt":
                snap = toPosix(Path(snap))
            if isinstance(snap, str):
                snap = Path(snap)
            snapFiles.append(snap)

        return self.validate_restore(dest, snapFiles, v, use_tls=use_tls)

    def validate_versions(
        self,
        out: str,
        remotepath: str,
        uploadedStats,
        isRegularFile: int = 1,
        isCBT: bool = False,
    ):
        # <item mod_time="2026/09/11 13:02:55" mdt_long="1789111975"  size="1048576" ver="1"/>
        mdt_pattern = r'mdt_long="([^"]*)"'
        size_pattern = r'size="([^"]*)"'
        ver_pattern = r'ver="([^"]*)"'
        stats = {}

        mdts = re.findall(mdt_pattern, out)
        sizes = re.findall(size_pattern, out)
        vers = re.findall(ver_pattern, out)
        if len(sizes) == len(mdts) and len(vers) == len(sizes):
            for m, s, v in zip(mdts, sizes, vers):
                stats[v] = {"mdt": m, "size": s, "ver": v}

        count = 0

        for key, value in stats.items():
            rp = str(Path(remotepath).parent)
            _src = self.source

            if isCBT:
                _src = self.cbt_source

            if not bool(isRegularFile) and not isCBT:
                _src = self.split_source

            src = str(_src)

            if os.name == "nt":
                rp = toPosix(Path(rp))
                src = toPosix(Path(src))

            rel = rp.split(src)[1].lstrip("/")
            actual_source = ""

            if rel == "":
                relFilePath = Path(remotepath).name
                replace = "snapshots"

                if not bool(isRegularFile) and not isCBT:
                    replace = "split_snapshots"
                if isCBT:
                    replace = "cbt_snapshots"

                actual_source = self.root.joinpath(replace, relFilePath)
                if os.name == "nt":
                    actual_source = toPosix(actual_source)
            else:
                name = Path(remotepath).name
                replace = "snapshots"

                if not bool(isRegularFile) and not isCBT:
                    replace = "split_snapshots"

                if isCBT:
                    replace = "cbt_snapshots"

                actual_source = self.root.joinpath(replace, rel, name)
                if os.name == "nt":
                    actual_source = toPosix(actual_source)

            if str(actual_source).strip() in uploadedStats:
                u_item_s = uploadedStats[str(actual_source)][int(key) - 1]
                d_item_s = value
                if (
                    int(u_item_s["size"]) == int(d_item_s["size"])
                    and int(u_item_s["mdt"]) == int(d_item_s["mdt"])
                    and int(u_item_s["ver"]) == int(d_item_s["ver"])
                ):
                    count = count + 1

        return count == TOTAL_VERSIONS - 1

    def _extract_fname(self, pattern, stdout: str, unique: bool = True) -> list[str]:
        # pattern = r'fname="([^"]*)"'
        itemsFound = re.findall(pattern, stdout)
        paths = []
        paths_set = set()
        for item in itemsFound:
            data = str(item)
            # `!@#$%^&    *()_+=-|;:\'         "?,<   .>
            # `!@#$%^&amp;*()_+=-|;:&apos;&quot;?,&lt;.&gt;
            # `!@#$%^&    *()_+=-|;:'\     "         ?,<.>,
            data = data.replace("&amp;", "&")
            data = data.replace("&apos;", "'")
            data = data.replace("&quot;", '"')
            data = data.replace("&lt;", "<")
            data = data.replace("&gt;", ">")
            if unique and data.strip() not in paths_set:
                paths_set.add(data.strip())
                paths.append(data.strip())
            if not unique:
                paths.append(data.strip())

        return paths

    def upload_get_ordered_file_paths(
        self, v, files, use_tls: bool = True
    ) -> list[Path]:

        tls_name = "tls"
        if not use_tls:
            tls_name = "no_tls"

        out = self.backup(v, files)

        if out is None:
            return self.finish()

        # details = out.get("stderr", "").strip()
        details = out.get("stdout", "").strip()  # if details == "" else details

        pattern = r'fname="([^"]*)"'
        uploadedFilePaths = self._extract_fname(pattern=pattern, stdout=details)
        return [Path("/").joinpath(path) for path in uploadedFilePaths]

    def get_ordered_split_file_paths(self, output: str, v: int) -> list[Path]:
        pattern = r'fname="([^"]*)"'
        uploadedFilePaths = self._extract_fname(pattern=pattern, stdout=output)
        paths = set()
        ordered_path_lists = []
        for path in uploadedFilePaths:
            p = Path("/").joinpath(path[:-5])
            if str(p) not in paths:
                paths.add(str(p))
                ordered_path_lists.append(p)

        return ordered_path_lists

    def log_to_file(self, message: str):
        with open("execution_debug.log", "a") as f:
            f.write(message + "\n")

    def update_versioned_files_in_db(
        self,
        v,
        meta: PathMetadata,
        file,
        deviceID,
        compID,
        is_Regular_file: int = 1,
        is_relative: bool = False,
        relPath: str = "",
        db: FileTreeDatabase | None = None,
    ):
        file_path = meta._to_pure_posix(file)

        if os.name == "nt":
            file = meta.fix_windows_path(file)

        metadata = meta.fetch_hierarchy_properties(str(file))
        # try:
        #     self.log_to_file(f"file_path: {file_path}")
        #     self.log_to_file(f"file     : {file}")
        #     self.log_to_file("=" * 90)
        #     self.log_to_file(f"metadata : {metadata}")
        #     self.log_to_file("=" * 90)
        #
        # except Exception as e:
        #     print("e -->< ", e)
        if self.db is None:
            raise ValueError("DB Not available")
        db_thread = self.db
        if db is not None:
            db_thread = db

        if v == 1:
            actual_file = Path(file)
            if is_relative:
                actual_file = Path(relPath)

            metadata[file_path]["checksum"] = sha256(actual_file)
            metadata[file_path]["vernum"] = 1

            db_thread.insert_path(
                file_path,
                pathProperties=metadata,
                device_id=deviceID,
                computer_id=compID,
                isRegularFile=is_Regular_file,
            )
        else:
            # record = self.db.get_by_path(file_path)
            record = db_thread.get_by_path_new(
                file_path,
                isRegularFile=is_Regular_file,
                computer_id=compID,
                device_id=deviceID,
            )
            if record is not None:
                data = update_version_info(
                    file=Path(file),
                    record=record,
                    file_path=file_path,
                    metadata=metadata,
                    v=v,
                    isRegularFile=is_Regular_file,
                )
                if db_thread is not None:
                    db_thread.update(data["uid"], data["record"])
                    db_thread.insert_version_record(data["version"])

    def cbt_backup(
        self,
        v: int,
        files: list[Path],
        cbt_info,
        use_tls: bool = True,
        newSplit: bool = False,
        empty_split_count: int = 0,
    ):
        all_files: list[Path] = files
        tls_name = "tls"

        if not use_tls:
            tls_name = "no_tls"
        if len(all_files) == 0:
            all_files = get_all_files_from_list(self.tool.env.fileListPath)

        origin_files_to_split: dict[str, Any] = {}

        fl = self.cbt_lists / f"{tls_name}_cbt_{v:03d}_sync_check.txt"
        split_count = 0

        for i, file in enumerate(all_files):
            mode = "a" if i > 0 else "w"
            stats = cbt_split_file(
                file_path=Path(file), fl_path=str(fl), mode=mode, split_size=SPLIT_SIZE
            )
            if stats is not None:
                path = stats["path"]
                origin_files_to_split[path] = stats
                split_count = len(stats["splits_info"])
                for f in stats["splits_info"]:
                    name = f["name"]
                    size = f["size"]
                    checksum = f["checksum"]
                    mdt = f["mdt"]
                    self.add_file(name=name, checksum=checksum, size=size, mdt=mdt)

        file_csv = self.cbt_source / f"{tls_name}_cbt_split_info_{v:03d}.json"

        self.write_file_info(file_csv)
        output = self.sync_check(str(fl), v=v, isCBT=True, use_tls=use_tls)
        session = output["session"]
        isInSync = output["inSync"]

        if isInSync:
            return {"inSync": isInSync}

        fl = self.cbt_lists / f"{tls_name}_cbt_{v:03d}_split_backup.txt"

        ordered_file_paths: list[Path] = []

        if session is not None:
            ordered_file_paths = self._split_backup(
                session=session,
                origin_files_to_split=origin_files_to_split,
                fl=fl,
                v=v,
                isCBT=True,
                cbt_info=cbt_info,
                use_tls=use_tls,
                newSplit=newSplit,
            )

            if newSplit:
                fl = self.cbt_lists / f"{tls_name}_cbt_{v:03d}_send_empt_split.txt"
                self.send_empty_split(
                    v=v,
                    sessionID=session,
                    fl=fl,
                    cbt_info=cbt_info,
                    origin_files_to_split=origin_files_to_split,
                )

            fl = self.cbt_lists / f"{tls_name}_cbt_{v:03d}_send_meta.txt"

            self._send_split_metadata(
                original_files_to_split=origin_files_to_split,
                sessionID=session,
                split_count=split_count,
                fl=fl,
                v=v,
                isCBT=True,
                use_tls=use_tls,
                newSplit=newSplit,
            )
            self._copy_snapshot(
                v=v,
                files=files,
                files_source=self.cbt_source,
                files_snapshot=self.cbt_snapshots,
            )
        return {
            "origin_files_to_split": origin_files_to_split,
            "ordered_file_paths": ordered_file_paths,
            "inSync": isInSync,
        }

    def run_backup_test(
        self,
        files: list[Path],
        split_files: list[Path],
        cbt_files: list[Path],
        link_files: list[Path],
        use_tls: bool,
    ):
        compID = self.tool.env.server_root
        deviceID = self.tool.env.device_id
        if int(self.tool.env.dedup):  # and not self.tool.env.device_id:
            data = self._create_bucket(True)
            deviceID = data.get("device_id", "")
            compID = data.get("server_root", "")
            if deviceID != "" and compID != "":
                self.tool.env.device_id = deviceID
                self.tool.env.server_root = compID
        print("+" * 90)
        print("compID: ", compID)
        print("deviceID: ", deviceID)
        print("+" * 90)
        total_versions = TOTAL_VERSIONS
        if not int(self.tool.env.auto_run):
            meta = PathMetadata()
            # 1. CBT Backup
            if int(self.tool.env.dedup):
                origin_files_to_split = {}

                for v in range(1, TOTAL_VERSIONS + 1):
                    cbt_info = mutate_cbt_files(
                        v=v,
                        files=cbt_files,
                        size=1024 * 1024 * 1,
                        empty_split_count=EMPTY_SPLIT_COUNT,
                    )
                    out = self.cbt_backup(
                        v,
                        files=cbt_files,
                        cbt_info=cbt_info,
                        use_tls=use_tls,
                        newSplit=True,
                        empty_split_count=EMPTY_SPLIT_COUNT,
                    )

                    inSync = out["inSync"]
                    if inSync:
                        total_versions -= 1
                        continue

                    origin_files_to_split = out["origin_files_to_split"]

                    ordered_file_paths = out["ordered_file_paths"]

                    for file in ordered_file_paths:
                        self.update_versioned_files_in_db(
                            v, meta, file, deviceID, compID, is_Regular_file=0
                        )
                        # copy_minfo(
                        #     root=self.root,
                        #     userRoot=Path(self.tool.env.userRoot),
                        #     username=self.tool.env.username,
                        #     server_root=compID,
                        #     minfo="vmware.vmdk_minfo",
                        #     filePath=str(file.parent),
                        #     v=v,
                        # )

                # 2. CBT - Restore and validate restores
                stats = {}

                for v in range(1, total_versions + 1):
                    batch_stat = self.split_restore(
                        original_files=origin_files_to_split,
                        v=v,
                        split_count=2,
                        isCBT=True,
                        use_tls=use_tls,
                    )
                    for k, v in batch_stat.items():
                        if k in stats:
                            stats[k].append(v)
                        else:
                            stats[k] = [v]

                # 2 a) verify cbt file versions

                for path in origin_files_to_split.keys():
                    file = Path(path)
                    r = self.tool.version_info(
                        True, rp=file, isRegularFile=0, isCBT=True, use_tls=use_tls
                    )
                    if r is None:
                        return
                    isVerified = self.validate_versions(
                        out=r["stdout"],
                        remotepath=str(file),
                        uploadedStats=stats,
                        isRegularFile=0,
                        isCBT=True,
                    )
                    self.add(
                        f"{'tls' if use_tls else 'no_tls'}_CBT-VERSION-HISTORY",
                        f"Retrieve & Verify version history of CBT file - {file.name}",
                        "PASS" if isVerified else "FAIL",
                        f"Version-info of {file.name} succeeds",
                        str(r["return_code"]),
                        r["stderr"],
                        f"Build: {self.tool.build.name}",
                        r["duration"],
                    )
                    try:
                        os.unlink(path)
                        for p in file.parent.rglob("*_[0-9][0-9][0-9][0-9]"):
                            if p.is_file() and not str(p).startswith("cbt_"):
                                os.unlink(str(p))
                    except Exception as e:
                        print(e)

                self.validate_backup(
                    isRegularFile=0,
                    module=f"{'tls' if use_tls else 'no_tls'}_CBT-AUTH-LIST",
                )

                # 3. Split Backup
                origin_files_to_split = {}

                for v in range(1, TOTAL_VERSIONS + 1):
                    mutate_files(v=v, files=split_files, size=1234)
                    out = self.split_backup(
                        v=v, files=split_files, split_count=7, use_tls=use_tls
                    )
                    origin_files_to_split = out["origin_files_to_split"]
                    ordered_file_paths = out["ordered_file_paths"]
                    for file in ordered_file_paths:
                        self.update_versioned_files_in_db(
                            v, meta, file, deviceID, compID, is_Regular_file=0
                        )
                    time.sleep(2)

                # 4. Validate Split & CBT backups
                self.validate_backup(
                    isRegularFile=0,
                    module=f"{'tls' if use_tls else 'no_tls'}_SPLIT-AUTH-LIST",
                    use_tls=use_tls,
                )

                # 5. Split Restore and validate restores
                stats = {}

                for v in range(1, TOTAL_VERSIONS + 1):
                    batch_stat = self.split_restore(
                        original_files=origin_files_to_split,
                        v=v,
                        split_count=SPLIT_COUNT,
                        use_tls=use_tls,
                    )
                    for k, v in batch_stat.items():
                        if k in stats:
                            stats[k].append(v)
                        else:
                            stats[k] = [v]
                    time.sleep(2)

                # 6. split version info validation
                for path in origin_files_to_split.keys():
                    file = Path(path)
                    r = self.tool.version_info(
                        True, rp=file, isRegularFile=0, use_tls=use_tls
                    )
                    if r is None:
                        return
                    isVerified = self.validate_versions(
                        out=r["stdout"],
                        remotepath=str(file),
                        uploadedStats=stats,
                        isRegularFile=0,
                    )
                    self.add(
                        f"{'tls' if use_tls else 'no_tls'}_SPLIT-VERSION-HISTORY",
                        f"Retrieve & Verify version history - {file.name}",
                        "PASS" if isVerified else "FAIL",
                        f"Version-info of {file.name} succeeds",
                        str(r["return_code"]),
                        r["stderr"],
                        f"Build: {self.tool.build.name}",
                        r["duration"],
                    )
                    try:
                        for v in range(SPLIT_COUNT):
                            suffix = f"_{v:04d}"
                            file = path + suffix
                            os.unlink(file)
                        os.unlink(file)
                    except Exception as e:
                        print(e)

            # 7. Regular file backup
            for v in range(1, TOTAL_VERSIONS + 1):
                mutate_files(v=v, files=files, size=self.size_mb)

                # self.tool.run(["killall", "idevsupdate"], name="sys_cmds")

                uploadOrderedFiles = self.upload_get_ordered_file_paths(
                    v, files, use_tls=use_tls
                )
                # copy_tmp_dump(
                #     self.root, Path(self.tool.env.userRoot), self.tool.env.username
                # )
                #
                for file in uploadOrderedFiles:
                    self.update_versioned_files_in_db(v, meta, file, deviceID, compID)
                # self.tool.run([self.updater_binary, "--daemon"], name="sys_cmds")

                time.sleep(2)

            # 8. regular file backup validation
            self.validate_backup(use_tls=use_tls)

            print("-" * 90)
            print("\n Restore Build Selection")
            print("-" * 90)
            print("1. Same")
            print("2. Opposite")
            # selection = input(">").strip()
            isBuildSame: bool = True
            # if selection == "2":
            # isBuildSame = False
            # else:
            # isBuildSame = True
            # self.tool.toogleBuild(False)
            # if not isBuildSame:
            #     self.tool.resetBuildToOriginal()

            # self.tool.resetRegression()

            # 9. Regular file restore & validation
            stats = {}

            for v in range(1, TOTAL_VERSIONS + 1):
                batch_stat = self.restore_version(
                    v, self.files, isBuildSame, use_tls=use_tls
                )
                for k, v in batch_stat.items():
                    if k in stats:
                        stats[k].append(v)
                    else:
                        stats[k] = [v]

            # 10. regular file version info validation

            for file in files:
                r = self.tool.version_info(True, rp=file, use_tls=use_tls)
                if r is None:
                    return
                isVerified = self.validate_versions(r["stdout"], str(file), stats)
                self.add(
                    f"{'tls' if use_tls else 'no_tls'}_REGULAR-FILE-VERSION-HISTORY",
                    f"Retrieve & Verify version history - {file.name}",
                    "PASS" if isVerified else "FAIL",
                    f"Version-info of {file.name} succeeds",
                    str(r["return_code"]),
                    r["stderr"],
                    f"Build: {self.tool.build.name}",
                    r["duration"],
                )
                try:
                    os.unlink(str(file))
                except Exception as e:
                    print(e)

            # 11 Backup Stat - 5 GB

        if int(self.tool.env.auto_run):
            self.backup_stat(compID=compID, deviceID=deviceID, use_tls=use_tls)

        # 11 Backup Stat - 5 GB - without TLS
        # self.toggle_tls(use_tls=False)
        #
        # self.backup_stat(compID=compID, deviceID=deviceID, use_tls=False)

        # self.reset_tls()

    def run(
        self,
        files: list[Path],
        split_files: list[Path],
        cbt_files: list[Path],
        link_files: list[Path],
    ):
        print("\n" + "#" * 90)
        print("BACKUP AND RESTORE REGRESSION")
        print("#" * 90)

        self.files = files

        # self.run_backup_test(files, split_files, cbt_files, link_files, use_tls=False)
        start = time.perf_counter()
        use_tls = False

        if int(self.tool.env.use_tls):
            use_tls = True
        self.run_backup_test(files, split_files, cbt_files, link_files, use_tls=use_tls)

        elapsed = time.perf_counter() - start

        passed = sum(r.status == "PASS" for r in self.results)
        failed = sum(r.status == "FAIL" for r in self.results)
        retries = sum(int(r.retry) for r in self.results)
        self.add(
            tid="BACKUP-RESULT",
            desc=f"PASS = {passed} | FAIL = {failed} | retries = {retries}",
            status="RESULT",
            expected=passed + failed,
            actual=passed,
            build="",
            details="",
            duration=f"{elapsed:02f}",
        )

        return self.finish()

    def send_empty_split(
        self,
        v: int,
        sessionID: str,
        fl: Path,
        cbt_info: dict[str, Any],
        origin_files_to_split: dict[str, Any],
    ):
        # /idevsutil --password-file=1234 --port=900 --xml-output / test5@localhost::home/ --pvt-key=1234 --add-progress --files-from=/opt/f.txt --device-id=5c0bD017950005990004094774b5z
        # --empty-split --session-id=1795004655086554 --split-backup2 --split-size=536870912
        #
        empty_splits = []
        for obj in cbt_info.values():
            splits = obj["empty"]
            for split in splits:
                empty_splits.append(split)

        prepare_filelist_for_empty_split(
            split_bkp_set_path=self.cbt_source,
            fl=fl,
            v=v,
            mode="w",
            original_files_to_split=origin_files_to_split,
            empty_splits=empty_splits,
        )

        args = ["--xml-output", f"--files-from={fl}", "/", self.tool.remote()]
        args.append("--split-backup2")
        args.append("--empty-split")
        args.append(f"--session-id={sessionID}")
        args.append(f"--split-size={SPLIT_SIZE}")

        r = self.tool.run(args=args, name=f"send_empty_split_{v}")

        if r is None:
            raise ValueError("Send Empty Split Failed. Exiting..")

        tc_name = "EMPTY_SPLIT"
        result = "FAIL"
        desc = f"Empty Split Backup - {v:03d}"
        result = "FAIL" if r["return_code"] != 0 else "PASS"
        self.add(
            tc_name,
            desc,
            f"{result}",
            "Sync Check",
            str(r["return_code"]),
            r["stderr"],
            f"Build: {self.tool.build.name}",
            r["duration"],
        )

    def sync_check(self, fl: str, v: int, isCBT: bool = False, use_tls: bool = True):
        # =======================
        # Command for sync-check:
        # =====================
        #  ./idevsutil --password-file=1234 --port=900 test3@localhost::home/
        #  --device-id=5c0bD015900616870005783114b5z --files-from=/opt/file.txt
        #  --sync-check --no-stat --pvt-key=1234
        #
        # File input:
        # Syntax: Filename:MDT$size$split_count
        # Example: /home/ARP/log.txt:1524789612$1073765830$3
        args = [
            # f"--files-from={self.split_bkp_syntax_path}",
            f"--files-from={fl}",
            "--xml-output",
            "--sync-check",
            "--no-stat",
            self.tool.remote(),
        ]

        tls_name = "tls"
        if not use_tls:
            tls_name = "no_tls"

        r = self.tool.run(args, f"{tls_name}_sync_check_{v:03d}")

        result = "FAIL"
        sessionID: str | None = None

        if r is None:
            raise ValueError("Sync Check Failed. Hence exiting...")

        out = r["stdout"]

        if out is None:
            raise ValueError("Nothing to read in the output")

        pattern = r'fname="([^"]*)"'
        fnames = self._extract_fname(pattern, out)
        pattern = r'status="([^"]*)"'
        statuses = self._extract_fname(pattern, out, unique=False)
        pattern = r'sessionID="([^"]*)"'
        sessions = self._extract_fname(pattern, out)
        session = list(set(sessions))
        sessionID = session[0]
        file_count = len(fnames)
        in_sync = 0
        for fname, status in zip(fnames, statuses):
            if status == "FAILURE":
                file_count -= 1
            if status == "SUCCESS":
                in_sync += 1

        result = "PASS" if file_count == 0 else "FAIL"

        tc_name = f"{tls_name}_SPLIT-BKP-SYNC-CHK"
        if isCBT:
            tc_name = f"{tls_name}_CBT-BKP-SYNC-CHK"

        desc = f"Split Backup Sync Check-{v:03d}"
        if isCBT:
            desc = f"CBT Backup Sync Check-{v:03d}"

        self.add(
            tc_name,
            desc,
            f"{result}",
            "Sync Check",
            str(r["return_code"]),
            r["stderr"],
            f"Build: {self.tool.build.name}",
            r["duration"],
        )
        isInSync = False
        if int(in_sync):
            isInSync = True
        return {"session": sessionID, "inSync": isInSync}

    def prepare_cbt_and_match(
        self, cbt_info, v: int, session, fl: Path, newSplit: bool = False
    ) -> dict[str, list]:
        matched_splits = []
        cbt = {}
        cbt_splits = []
        for value in cbt_info.values():
            if len(value["matched"]) > 0:
                matched_splits.extend(value["matched"])
            for split_fname, blocks in value["cbt"].items():
                cbt_splits.append(split_fname)
                for block in blocks:
                    name = Path(split_fname).name
                    new_name = "cbt_" + name
                    new_cbt_split_path = Path(split_fname).parent.joinpath(new_name)
                    key = str(new_cbt_split_path)
                    if key not in cbt:
                        cbt[key] = [block]
                    else:
                        cbt[key].append(block)

        for cbt_path, blocks in cbt.items():
            with Path(cbt_path).open("w", encoding="utf-8") as f:
                for block in blocks:
                    f.writelines(str(block) + "\n")

        if not newSplit:
            for match in matched_splits:
                split_fname = Path(match)
                with split_fname.open("wb") as f:
                    f.write(b"")

        with fl.open("w", encoding="utf-8") as f:
            for match in matched_splits:
                path = match
                if newSplit:
                    fname = Path(path).name
                    name_parts = fname.split("_")
                    suffix = ""
                    name = ""
                    if len(name_parts) > 1:
                        suffix = name_parts[-1]
                        name = name_parts[-2]
                    else:
                        raise ValueError("Invalid split name")
                    path = str(Path(path).parent.joinpath(name))
                    if os.name == "nt":
                        path = str(toPosix(Path(path)))

                    f.writelines(path + ":" + suffix + "\n")
                else:
                    if os.name == "nt":
                        path = str(toPosix(Path(path)))
                    f.writelines(path + ":" + session + "\n")

        return {"cbt": cbt_splits, "match": matched_splits}

    def send_cbt_match(
        self,
        fl: Path,
        v: int,
        use_tls: bool = True,
        newSplit: bool = False,
        sessionID: str = "",
    ):
        args = [
            "--xml-output",
            "--add-progress",
            "--match-split" if not newSplit else "--match-split2",
            "--split-backup2",
            f"--files-from={fl}",
            "/",
            self.tool.remote(),
            f"--split-size={SPLIT_SIZE}",
        ]
        if newSplit and sessionID != "":
            args.append(f"--session-id={sessionID}")

        tls_name = "tls"
        if not use_tls:
            tls_name = "no_tls"
        r = self.tool.run(args, f"{tls_name}_cbt_send_match_{v:03d}")

        result = "FAIL"

        if r is not None:
            result = "PASS" if r["return_code"] == 0 else "FAIL"

        self.add(
            f"{tls_name}_CBT-MATCH",
            f"Sending CBT Match splits-{v:03d}",
            f"{result}",
            "Match Split",
            str(r["return_code"]),
            r["stderr"],
            f"Build: {self.tool.build.name}",
            r["duration"],
        )

    def _split_backup(
        self,
        session: str,
        origin_files_to_split: dict[str, Any],
        fl: Path,
        v: int,
        isCBT: bool = False,
        cbt_info={},
        use_tls: bool = True,
        newSplit: bool = False,
    ):
        # =======================
        # Command for split backup:
        # =====================
        #  ./idevsutil --password-file=1234 --port=900 / test3@localhost::home/
        #  --device-id=5c0bD015900593180007972994b5z
        #  --files-from=/opt/file1.txt --split-backup --pvt-key=1234
        # Syntax: Split file name:session_id
        # Example: /home/ARP/log.txt_0000:1590059456666234
        # File input[Session Id will be obtained from sync check command]:

        cbt_splits = []
        tls_name = "tls"
        if not use_tls:
            tls_name = "no_tls"

        if v > 1 and isCBT:
            fl_match = self.cbt_lists / f"{tls_name}_cbt_{v:03d}_match.txt"

            cbt_match_info = self.prepare_cbt_and_match(
                cbt_info=cbt_info, v=v, session=session, fl=fl_match, newSplit=newSplit
            )
            cbt_splits = cbt_match_info["cbt"]
            match = cbt_match_info["match"]
            if len(match) > 0:
                self.send_cbt_match(
                    fl=fl_match,
                    v=v,
                    use_tls=use_tls,
                    newSplit=newSplit,
                    sessionID=session,
                )

        empty_splits = []
        if newSplit:
            for obj in cbt_info.values():
                splits = obj["empty"]
                for split in splits:
                    empty_splits.append(split)

        add_split_files_with_session(
            split_bkp_set_path=self.split_source if not isCBT else self.cbt_source,
            sessionID=session,
            fl=fl,
            mode="w",
            original_files_to_split=origin_files_to_split,
            isCBT=isCBT,
            cbt_splits=cbt_splits,
            v=v,
            empty_splits=empty_splits,
        )
        args = [
            "--xml-output",
            f"--files-from={fl}",
            "/",
            "--split-backup" if not isCBT else "--split-backup2",
            self.tool.remote(),
        ]
        if isCBT:
            args.append(f"--split-size={SPLIT_SIZE}")
        if isCBT and v > 1:
            args.append("--cbt")

        name = f"{tls_name}_split_backup_{v:03d}"
        if isCBT:
            name = f"{tls_name}_cbt_split_backup_{v:03d}"

        r = self.tool.run(args, name)
        result = "FAIL"
        ordered_file_paths = []

        if r is not None:
            result = "PASS" if r["return_code"] == 0 else "FAIL"
            ordered_file_paths = self.get_ordered_split_file_paths(
                output=r["stdout"], v=v
            )

        tc_name = f"{tls_name}_SPLIT-SPLITBACKUP"
        if isCBT:
            tc_name = f"{tls_name}_CBT-SPLITBACKUP"

        desc = f"CBT Backup After Sync Check-{v:03d}"
        if not isCBT:
            desc = f"Split Backup After Sync Check-{v:03d}"

        self.add(
            tc_name,
            desc,
            f"{result}",
            "Split Backup",
            str(r["return_code"]),
            r["stderr"],
            f"Build: {self.tool.build.name}",
            r["duration"],
        )

        return ordered_file_paths

    def _send_split_metadata(
        self,
        original_files_to_split: dict[str, Any],
        sessionID: str,
        split_count: int,
        fl: Path,
        v: int,
        isCBT: bool = False,
        use_tls: bool = True,
        newSplit: bool = False,
    ):
        # =======================
        # Command for Metadata-send:
        # =======================
        # ./idevsutil --password-file=1234 --port=900
        # --xml-output / test5@localhost::home/ --device-id=5c0bD015900480780007683194b5z
        # --files-from=/opt/file2.txt --metadata-send --pvt-key=1234 --type
        #
        # File input[Pass same session id which is used in split backup]:
        # Syntax: Config.xml file name:MDT$size$split_count$session_id
        # Example: /home/ARP/log.txt_config.xml:1524789612$1073765760$2$1590052109775811
        #

        # --xml-output / test5@localhost::home/ --device-id=5c0bD015900480780007683194b5z
        # --files-from=/opt/file2.txt --metadata-send --pvt-key=1234 --type
        add_split_files_metadata(
            # split_metadata_fl=Path(self.split_bkp_syntax_path),
            split_metadata_fl=fl,
            original_split_files=original_files_to_split,
            split_count=split_count,
            sessionID=sessionID,
        )
        args = [
            "--xml-output",
            "/",
            # f"--files-from={self.split_bkp_syntax_path}",
            f"--files-from={fl}",
            "--metadata-send",
            self.tool.remote(),
        ]
        tls_name = "tls"
        if not use_tls:
            tls_name = "no_tls"
        r = self.tool.run(args, f"{tls_name}_split_send_metadata_{v:03d}")
        result = "FAIL"

        if r is not None:
            result = "PASS" if r["return_code"] == 0 else "FAIL"

        tc_name = f"{tls_name}_SPLIT-SEND-METADATA"
        if isCBT:
            tc_name = f"{tls_name}_CBT-SEND-METADATA"

        desc = f"Split Backup Send Metadata-{v:03d}"

        if isCBT:
            desc = f"CBT Backup Send Metadata-{v:03d}"

        self.add(
            tc_name,
            desc,
            f"{result}",
            "Send Metadata",
            str(r["return_code"]),
            r["stderr"],
            f"Build: {self.tool.build.name}",
            r["duration"],
        )

        return result == "PASS"

    def split_receive_metadata(
        self, fl: Path, dst: str, v: int, isCBT: bool = False, use_tls: bool = False
    ):
        # Metadata-receive:
        # ==============
        # Input: /IDDriveImage/random_1gb_file1.bin_config.xml_IBVER001
        # Ex:
        # ./idevsutil --xml-output --add-progress --files-from=/home/opt/file.txt
        # --device-id=5c0bD017718384600007254654b5z --password-file=1234 --port=900 test1@localhost::home/
        # /home/IDdr/
        # --metadata-receive
        tls_name = "tls"
        if not use_tls:
            tls_name = "no_tls"
        destination = dst
        if os.name == "nt":
            destination = toPosix(Path(dst))

        args = [
            "--xml-output",
            "--add-progress",
            f"--files-from={fl}",
            self.tool.remote(),
            destination,
            "--metadata-receive",
        ]
        r = self.tool.run(args, f"{tls_name}_receive_metadata_{v:03d}")

        if r is None:
            raise ValueError("Connection to Server Failed")

        result = "FAIL"
        metadata = {}
        result = "PASS" if r["return_code"] == 0 else "FAIL"
        output = r["stdout"]
        metadata = extract_split_received_metadata(output)

        tc_name = f"{tls_name}_SPLIT-RESTORE-RECEIVE-METADATA"
        desc = f"Split Restore Receive Metadata-{v:03d}"

        if isCBT:
            tc_name = f"{tls_name}_CBT-RESTORE-RECEIVE-METADATA"
            desc = f"CBT Restore Receive Metadata-{v:03d}"

        self.add(
            tc_name,
            desc,
            f"{result}",
            "Receive Metadata",
            str(r["return_code"]),
            r["stderr"],
            f"Build: {self.tool.build.name}",
            r["duration"],
        )
        return metadata

    def _split_restore(
        self,
        split_meta: dict[str, Any],
        fl: Path,
        dst: str = "/",
        v: int = 1,
        isCBT: bool = False,
        use_tls: bool = False,
    ):
        # Split-res
        # ./idevsutil --xml-output --add-progress --files-from=/home/opt/file.txt  --device-id=5c0bD017718384600007254654b5z --password-file=1234 --port=900 test1@localhost::home/ /home/IDdr/ --split-res
        # input should be split file with version no
        # IBVER001
        # input /home/opt/sandeep/split_backup_files/file_00001.bin_00000_IBVER001
        split_restore_create_split_restore_file(
            fl=fl,
            split_meta=split_meta,
            v=v,
        )
        destination = dst
        if os.name == "nt":
            destination = toPosix(Path(dst))
        args = [
            "--xml-output",
            "--add-progress",
            f"--files-from={fl}",
            self.tool.remote(),
            destination,
            "--split-res",
        ]
        tls_name = "tls"
        if not use_tls:
            tls_name = "no_tls"
        r = self.tool.run(args, f"{tls_name}_split_restore_{v:03d}")
        result = "FAIL"
        if r is not None:
            result = "PASS" if r["return_code"] == 0 else "FAIL"

        tc_name = f"{tls_name}_SPLIT-RESTORE-SPLITS"
        if isCBT:
            tc_name = f"{tls_name}_CBT-RESTORE-SPLITS"

        self.add(
            tc_name,
            f"Restore Splits-{v:03d}",
            f"{result}",
            "Restore Splits",
            str(r["return_code"]),
            r["stderr"],
            f"Build: {self.tool.build.name}",
            r["duration"],
        )
        return result == "PASS"

    def merge_splits(
        self,
        target_file: str,
        split_count: int,
        v: int,
        isCBT: bool = False,
        use_tls: bool = False,
    ):
        # Merge
        # ./idevsutil --password-file=1234 --port=900 --xml-output --pvt-key=1234 --device-id=5c0bD017718384600007254654b5z test1@localhost::home/
        # --destination-file="/home/IDdr/IDDriveImage/random_1gb_file1.bin"
        # --type  --merge-file
        # --split-count=3
        target = target_file
        if os.name == "nt":
            target = toPosix(Path(target_file))

        args = [
            "--xml-output",
            "--merge-file",
            "--type",
            f"--destination-file={target}",
            f"--split-count={split_count}",
            self.tool.remote(),
        ]
        tls_name = "tls"
        if not use_tls:
            tls_name = "no_tls"
        r = self.tool.run(args, f"{tls_name}_merge_splits_{v:03d}")
        result = "FAIL"
        if r is not None:
            result = "PASS" if r["return_code"] == 0 else "FAIL"

        name = Path(target_file).name
        tc_name = f"{tls_name}_SPLIT-MERGE-SPLITS"
        if isCBT:
            tc_name = f"{tls_name}_CBT-MERGE-SPLITS"

        self.add(
            tc_name,
            f"Merge Splits-{name}:IBVER{v:03d}",
            f"{result}",
            "Merge Splits",
            str(r["return_code"]),
            r["stderr"],
            f"Build: {self.tool.build.name}",
            r["duration"],
        )
        return result == "PASS"

    def split_restore(
        self,
        original_files: dict[str, Any],
        v: int,
        split_count: int,
        isCBT: bool = False,
        use_tls: bool = False,
    ):
        tls_name = "tls"
        if not use_tls:
            tls_name = "no_tls"

        src = self.split_source
        dst = self.split_restored / f"V{v:03d}"
        snapshot = self.split_snapshots
        filelist = self.split_lists
        receive_meta_name = f"{tls_name}_restore_{v:03d}_receive_metadata.txt"
        split_restore_name = f"{tls_name}_restore_{v:03d}_split_restore.txt"

        if isCBT:
            src = self.cbt_source
            dst = self.cbt_restored / f"V{v:03d}"
            snapshot = self.cbt_snapshots
            filelist = self.cbt_lists
            receive_meta_name = f"{tls_name}_cbt_{v:03d}_receive_metadata.txt"
            split_restore_name = f"{tls_name}_cbt_{v:03d}_split_restore.txt"

        fl: Path = filelist / receive_meta_name

        split_restore_create_config_xml_file(fl, src, v=v)
        # dst = input("Restore Location: ").strip() or "/"
        snapFiles: list[Path] = []

        for file_path in original_files.keys():
            file = Path(file_path)
            source: str = ""
            absPath: str = ""
            relPath: str = ""
            if os.name == "nt":
                source = toPosix(src)
                absPath = toPosix(file.parent)
            else:
                source = str(src)
                absPath = str(file.parent)

            relPath = absPath.split(source)[1].lstrip("/")

            versioned = ""
            if relPath == "":
                versioned = file.name + f"_V{v:03d}"
            else:
                versioned = relPath + "/" + file.name + f"_V{v:03d}"

            snap = snapshot / versioned

            if os.name == "nt":
                snap = toPosix(Path(snap))

            if isinstance(snap, str):
                snap = Path(snap)

            snapFiles.append(snap)

        if not dst.exists():
            dst.mkdir(parents=True, exist_ok=True)

        split_meta = self.split_receive_metadata(
            fl=fl, dst=str(dst), v=v, isCBT=isCBT, use_tls=use_tls
        )

        # fl = self.split_lists / f"restore_{v:03d}_split_restore.txt"
        fl = filelist / split_restore_name

        self._split_restore(
            split_meta=split_meta,
            fl=fl,
            dst=str(dst),
            v=v,
            isCBT=isCBT,
            use_tls=use_tls,
        )

        for path, value in original_files.items():
            abs_path = Path(dst).joinpath(path.lstrip("/"))
            if os.name == "nt":
                path_posix = toPosix(Path(path)).lstrip("/")
                abs_path = Path(dst).joinpath(path_posix)
            count = len(value["splits_info"])

            self.merge_splits(
                target_file=str(abs_path),
                split_count=count,
                v=v,
                isCBT=isCBT,
                use_tls=use_tls,
            )

        return self.validate_restore(
            dest=dst,
            uploadedFiles=snapFiles,
            v=v,
            isRegularFile=0,
            original_files_dict=original_files,
            isCBT=isCBT,
            use_tls=use_tls,
        )

    def split_backup(
        self, v: int, split_count: int, files: list[Path] = [], use_tls: bool = True
    ) -> dict[str, Any]:
        all_files: list[Path] = files

        if len(all_files) == 0:
            all_files = get_all_files_from_list(self.tool.env.fileListPath)
        origin_files_to_split: dict[str, Any] = {}
        tls_name = "tls"
        if not use_tls:
            tls_name = "no_tls"

        fl = self.split_lists / f"{tls_name}_backup_{v:03d}_sync_check.txt"

        for i, file in enumerate(all_files):
            mode = "a" if i > 0 else "w"
            stats = split_file(
                file_path=str(file),
                split_count=split_count,
                # fl_path=self.split_bkp_syntax_path,
                fl_path=str(fl),
                mode=mode,
            )
            if stats is not None:
                path = stats["path"]
                origin_files_to_split[path] = stats
                for f in stats["splits_info"]:
                    name = f["name"]
                    size = f["size"]
                    checksum = f["checksum"]
                    mdt = f["mdt"]
                    self.add_file(name=name, checksum=checksum, size=size, mdt=mdt)

        file_csv = self.split_source / f"{tls_name}_split_info_{v:03d}.json"
        self.write_file_info(file_csv)

        output = self.sync_check(str(fl), v=v)
        session = output["session"]
        isInSync = output["inSync"]

        fl = self.split_lists / f"{tls_name}_backup_{v:03d}_split_backup.txt"

        ordered_file_paths: list[Path] = []
        if session is not None:
            ordered_file_paths = self._split_backup(
                session,
                origin_files_to_split=origin_files_to_split,
                fl=fl,
                v=v,
                use_tls=use_tls,
            )

            fl = self.split_lists / f"{tls_name}_backup_{v:03d}_send_meta.txt"

            self._send_split_metadata(
                original_files_to_split=origin_files_to_split,
                sessionID=session,
                split_count=split_count,
                fl=fl,
                v=v,
                use_tls=use_tls,
            )
            self._copy_snapshot(
                v=v,
                files=files,
                files_source=self.split_source,
                files_snapshot=self.split_snapshots,
            )
        return {
            "origin_files_to_split": origin_files_to_split,
            "ordered_file_paths": ordered_file_paths,
            "inSync": isInSync,
        }

    def validate_backup(
        self, isRegularFile: int = 1, module: str = "SPLIT", use_tls: bool = True
    ):
        print("-" * 90)
        if bool(isRegularFile):
            print("FULL & INC Backup Complete. Validating Results..")
        else:
            print("FULL & INC Split Backup Complete. Validating Results..")
        print("-" * 90)

        all_files = self.db.get_all(table="ibtable", isRegularFile=isRegularFile)
        dirs = {}
        tls_name = "tls"
        if not use_tls:
            tls_name = "no_tls"
        for item in all_files:
            id = item["uid"]
            if id != "":
                itempath = self.db.get_path_by_uid(id)
                parent = str(Path(itempath).parent)
                if os.name == "nt":
                    parent = Path(itempath).parent.as_posix()
                name = Path(itempath).name
                if parent not in dirs:
                    dirs[parent] = [name]
                else:
                    dirs[parent].append(name)

        for dir, children in dirs.items():
            name = f"{tls_name}_auth_list" + str(dir).replace("/", "_")
            r = self.tool.auth_list(
                True, remotePath=dir, isRegularFile=isRegularFile, name=name
            )
            # r = self.tool.search(isSuiteRunning=True, filesOnly=True)
            tc_name = (
                f"{tls_name}_REGULAR-FILE-AUTH-LIST" if bool(isRegularFile) else module
            )

            if r["return_code"] != 0:
                self.add(
                    tc_name,
                    f"Not all Files Present in cloud after upload - Actual [{len(self.files)}] has to be present",
                    "FAIL",
                    "Return code 0",
                    str(r["return_code"]),
                    r["stderr"],
                    f"Build: {self.tool.build.name}",
                    r["duration"],
                )
                return False

            else:
                pattern = r'fname="([^"]*)"'
                itemsFound = re.findall(pattern, r["stdout"])

                items = set()

                for name in children:
                    items.add(name)

                for _, item in enumerate(itemsFound):
                    data = str(item)
                    # `!@#$%^&    *()_+=-|;:\'         "?,<   .>
                    # `!@#$%^&amp;*()_+=-|;:&apos;&quot;?,&lt;.&gt;
                    # `!@#$%^&    *()_+=-|;:'\     "         ?,<.>,
                    data = data.replace("&amp;", "&")
                    data = data.replace("&apos;", "'")
                    data = data.replace("&quot;", '"')
                    data = data.replace("&lt;", "<")
                    data = data.replace("&gt;", ">")
                    try:
                        items.remove(data.strip())
                    except Exception as e:
                        print(f"Key not found: {data.strip()}", e)

                self.add(
                    tc_name,
                    f"Items Supposed to be Present in {dir} after upload - {len(children)}",
                    f"{'PASS' if len(items) == 0 else 'FAIL'}",
                    "Return code 0",
                    str(r["return_code"]),
                    r["stderr"],
                    f"Build: {self.tool.build.name}",
                    r["duration"],
                )
        # self.finish()

    def write_file_info(self, json_path: Path):
        json_path.write_text(
            json.dumps([asdict(r) for r in self.filesInfo], indent=2), encoding="utf-8"
        )
        self.filesInfo = []

    def finish(self, name: str = ""):
        passed = sum(r.status == "PASS" for r in self.results)
        failed = sum(r.status == "FAIL" for r in self.results)
        json_path = ""
        csv_path = ""

        if name == "":
            json_path = self.root / "regression_results.json"
            csv_path = self.root / "regression_results.csv"
        else:
            json_path = self.root / f"{name}.json"
            csv_path = self.root / f"{name}.csv"

        json_path.write_text(
            json.dumps([asdict(r) for r in self.results], indent=2), encoding="utf-8"
        )

        with csv_path.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(
                f,
                fieldnames=list(asdict(self.results[0]).keys())
                if self.results
                else [
                    "test_id",
                    "description",
                    "status",
                    "expected",
                    "actual",
                    "build",
                    "details",
                    "duration",
                ],
            )
            w.writeheader()
            for r in self.results:
                w.writerow(asdict(r))

        print("\n" + "=" * 90)
        print(f"BACKUP & RESTORE REGRESSION COMPLETE: PASS={passed} FAIL={failed}")
        print(f"CSV: {csv_path}")
        print(f"JSON: {json_path}")
        print("=" * 90)
        return failed == 0
