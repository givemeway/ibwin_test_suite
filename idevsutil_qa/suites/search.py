from __future__ import annotations

import csv
import random
import time
import re
import json
from dataclasses import asdict
from pathlib import Path
from typing import List, Optional, Any

from ..core.idevsutil import IdevsUtil
from ..models import Result
from ..utils import build_file_tree, all_nodes, copy_tmp_dump
from ..db import FileTreeDatabase


class SearchSuite:
    """Interactive search commands and executable search regression tests."""

    def __init__(
        self,
        idevs: IdevsUtil,
        run_dir: Optional[Path] = None,
        db: FileTreeDatabase | None = None,
        files: list[Path] = [],
    ):
        self.tool = idevs
        self.files = files
        self.run_dir = run_dir or idevs.run_dir
        self.results: list[Result] = []
        self.isSearchSuiteRunning = False
        self.seed = 1234
        self.db = db
        self.updater_binary = Path(self.tool.build.working_dir).parent.joinpath(
            "UPDATER", "src", "idevsupdate"
        )

    def _record(
        self,
        test_id: str,
        description: str,
        result: dict,
        details: str,
        duration: str = "",
    ) -> bool:
        """Convert an idevsutil execution result into a QA PASS/FAIL."""
        passed = result.get("passed", False)
        expected = result.get("expected", "")
        actual = result.get("actual", "")
        status = "PASS" if passed else "FAIL"
        self.results.append(
            Result(
                test_id=test_id,
                expected=f"Expected {expected} items in search",
                actual=f"Actual {actual} items in search",
                description=description,
                status=status,
                build=f"{self.tool.build.name} - {self.tool.build.release}",
                details=details,
                duration=duration,
            )
        )
        print(f"[{status}] {test_id} - {description}")
        return passed

    def delete_items(self, v: int = 1, remotePath: str = "/", seed: int = 412384):
        if self.db is None:
            return

        fl: Path = self.run_dir / "filelist.txt"

        all_items_ibtable = self.db.get_all(isRegularFile=1)
        rng = random.Random(seed)

        folders_only = []
        files_only = []
        for item in all_items_ibtable:
            if int(item["is_folder"]):
                folders_only.append(item)
            if not int(item["is_folder"]):
                files_only.append(item)

        choice = rng.choice(["folder", "file"])
        toDelete: dict[str, Any] | None = None

        if choice == "folder" and len(folders_only) > 0:
            print("Folder is the Choice")
            toDelete = rng.choice(folders_only)

        if choice == "file" and len(files_only) > 0:
            print("File is the Choice")
            toDelete = rng.choice(files_only)

        itemsToWriteOnFilelist = set()
        itemsToCompare: set[str] = set()
        itemsSupposedToBeDeleted = set()

        if toDelete is not None:
            if int(toDelete["is_folder"]):
                # children = self.db.list_record_children(toDelete["parent_id"])
                # for child in children:
                #    path = self.db.get_path_by_uid(child["uid"])
                #    itemsToWriteOnFilelist.add(path)
                with fl.open("w", encoding="utf-8") as f:
                    path = self.db.get_path_by_uid(toDelete["uid"])
                    f.write(path + "\n")

            else:
                path = self.db.get_path_by_uid(toDelete["uid"]).rstrip("/")
                itemsToWriteOnFilelist.add(path)
                with fl.open("w", encoding="utf-8") as f:
                    for item in itemsToWriteOnFilelist:
                        f.writelines(item + "\n")

            if int(self.tool.env.dedup) == 1:
                self.tool.env.device_id = toDelete["device_id"]

            # self.tool.run(["killall", "idevsupdate"], name="sys_cmds")
            out = self.tool.delete_items(fl=str(fl), isSuiteRunning=True, v=str(v))

            # copy_tmp_dump(
            #     self.run_dir, Path(self.tool.env.userRoot), self.tool.env.username
            # )
            # self.tool.run([self.updater_binary, "--daemon"], name="sys_cmds")

            # time.sleep(5)

            # details = out.get("stderr", "").strip()
            details = out.get("stdout", "").strip()  # if details == "" else details

            itemsDeletedWithServerRoot = self._extract_fname(details)
            itemsDeletedWithoutServerRoot: set[str] = set()

            self.db.delete(toDelete["uid"], move_to_trash=True)
            trash_items = self.db.get_all(table="trash")

            for item in trash_items:
                path = self.db.get_path_by_uid(
                    item["uid"],
                    table="trash",
                    parent_id_ibtable=item["parent_id_ibtable"],
                )

                if path is not None:
                    if not int(item["is_folder"]):
                        path = path.rstrip("/")
                    itemsSupposedToBeDeleted.add(path)

            if int(self.tool.env.dedup) == 1:
                for item in itemsDeletedWithServerRoot:
                    parts = item.split("/")[2:]
                    p = "/" + "/".join(parts)
                    itemsDeletedWithoutServerRoot.add(p)

            itemsToCompare = (
                itemsDeletedWithoutServerRoot
                if int(self.tool.env.dedup) == 1
                else itemsDeletedWithServerRoot
            )

            for item in itemsSupposedToBeDeleted:
                try:
                    itemsToCompare.remove(item)
                except:
                    print("Key Not found: ", item)

            result = {
                "expected": len(itemsSupposedToBeDeleted),
                "passed": False,
                "actual": len(itemsDeletedWithServerRoot),
            }

            if len(itemsToCompare) == 0:
                result["passed"] = True

            test_id = f"SEARCH-{v:03d}"
            description = "Delete Item"

            self._record(
                test_id=test_id,
                description=description,
                result=result,
                details=details,
                duration=out["duration"],
            )

        return itemsSupposedToBeDeleted

    def search_recent_files(
        self, v: int = 1, recent: int = 0, key: str = "", dst: str = "/"
    ):
        args = [
            "--search",
            "--xml-output",
            "--file",
            f"--recent={recent}",
            self.tool.remote(dst),
        ]
        if key != "":
            args.append(f"--search-key={key}")

        test_id = f"SIMPLE-SEARCH-{v:03d}"
        log_name = f"SEARCH-{v:03d}"
        name = "Simple Search - Recent Files"

        out = self.tool.run(args, log_name)
        # details = out.get("stderr", "").strip()
        details = out.get("stdout", "").strip()  # if details == "" else details

        itemsFoundInSearch = self._extract_fname(details)
        itemsToMatch = set()

        all_items_ibtable = self.db.get_all(
            table="ibtable",
            order_by="rowid",
            sort="desc",
            limit=recent,
            is_folder=0,
        )

        for item in all_items_ibtable:
            if not int(item["is_folder"]):
                path: str
                if (
                    int(self.tool.env.dedup) == 1
                    and item["device_id"] == self.tool.env.device_id
                ):
                    path = self.db.get_path_by_uid(item["uid"])
                else:
                    path = self.db.get_path_by_uid(item["uid"])
                itemsToMatch.add(path.rstrip("/"))

        result = self.validate_search(itemsToMatch, itemsFoundInSearch)
        self._record(
            test_id=test_id,
            description=name,
            result=result,
            details=details,
            duration=out["duration"],
        )

    def search_simple(
        self,
        filesOnly: bool,
        foldersOnly: bool,
        v: int = 1,
        key: str = "",
        dst: str = "/",
    ):
        """
        ./idevsutil --search test5@localhost::home/
            --port=900 --password-file=1234 --xml-output --device-id=
        --Above is root/account search

        ./idevsutil --search --search-key=.jpg:file test5@localhost::home/
        --port=900 --password-file=1234 --xml-output --device-id=

        """
        # key = input("Search Keyword: ").strip() or ""
        # dst = input("Remote DST path: ").strip() or "/"
        args = ["--xml-output", "--search", self.tool.remote(dst)]

        if self.db is None:
            return

        if key != "":
            args.append(f"--search-key={key}")
        if filesOnly:
            args.append("--file")
        if foldersOnly:
            args.append("--folder")
        name = "Simple Search - Files & Folders"
        log_name = "search_simple_all_files_folders"
        if filesOnly:
            name = "Simple Search - Files Only"
            log_name = "search_simple_files_only"
        if foldersOnly:
            name = "Simple Search - Folders Only"
            log_name = "search_simple_folders_only"

        test_id = f"SIMPLE-SEARCH-{v:03d}"

        out = self.tool.run(args, log_name, isMultiple_device_id=False)
        # details = out.get("stderr", "").strip()
        details = out.get("stdout", "").strip()  # if details == "" else details

        itemsFoundInSearch = self._extract_fname(details)
        itemsToMatch = set()

        folders: bool = False
        files: bool = False

        if not foldersOnly and not filesOnly:
            folders = True
            files = True
        if foldersOnly and not filesOnly:
            folders = True
            files = False
        if filesOnly and not foldersOnly:
            files = True
            folders = False
        # sql_stmt = (
        #     f"SELECT * FROM ibtable WHERE computer_id = {self.tool.env.device_id}"
        # )
        sql_stmt = f"SELECT * FROM ibtable WHERE device_id='{self.tool.env.device_id}'"
        all_items_ibtable = self.db.get_all(table="ibtable", stmt=sql_stmt)

        if folders:
            for item in all_items_ibtable:
                if int(item["is_folder"]):
                    path: str
                    if (
                        int(self.tool.env.dedup) == 1
                        and item["device_id"] == self.tool.env.device_id
                    ):
                        path = self.db.get_path_by_uid(item["uid"])
                    else:
                        path = self.db.get_path_by_uid(item["uid"])
                    itemsToMatch.add(path)
        if files:
            for item in all_items_ibtable:
                if not int(item["is_folder"]):
                    path: str
                    if (
                        int(self.tool.env.dedup) == 1
                        and item["device_id"] == self.tool.env.device_id
                    ):
                        path = self.db.get_path_by_uid(item["uid"])
                    else:
                        path = self.db.get_path_by_uid(item["uid"])
                    itemsToMatch.add(path.rstrip("/"))

        result = self.validate_search(itemsToMatch, itemsFoundInSearch)
        self._record(
            test_id=test_id,
            description=name,
            result=result,
            details=details,
            duration=out["duration"],
        )

        return details

    def search_trash(
        self,
        toBeMatched: set[str] = set(),
        v: int = 1,
        expected: int = 0,
        key: str = "",
        dst: str = "/",
    ):
        """
        ./idevsutil --search --trash test5@localhost::home/
        --port=900 --password-file=1234 --xml-output --device-id=
        """
        # key = input("Search Keyword: ").strip() or ""
        # dst = input("Remote DST path: ").strip() or "/"
        args = ["--xml-output", "--search", "--trash", self.tool.remote(dst)]

        if key != "":
            args.append(f"--search-key={key}")
        out = self.tool.run(args, "search_trash")
        # details = out.get("stderr", "").strip()
        details = out.get("stdout", "").strip()  # if details == "" else details

        itemsFoundInSearch = self._extract_fname(details)
        itemsToMatch = toBeMatched

        result = self.validate_search(itemsToMatch, itemsFoundInSearch)
        test_id = f"SEARCH-{v:03d}"
        description = "Search Trash"
        self._record(
            test_id=test_id,
            description=description,
            result=result,
            details=details,
            duration=out["duration"],
        )

    def search_all(
        self,
        key: str = "",
        dst: str = "/",
    ):
        """
        ./idevsutil --search --all test5@localhost::home/
        --port=900 --password-file=1234 --xml-output --device-id=
        """
        #        key = input("Search Keyword: ").strip() or ""
        #        dst = input("Remote DST path: ").strip() or "/"
        args = ["--xml-output", "--search", "--all", self.tool.remote(dst)]

        if key != "":
            args.append(f"--search-key={key}")

    def search_file_index64(self, idx: int = 0, key: str = "", dst: str = "/"):
        """
        ./idevsutil --search --file-index64=0 --app-index64 test5@localhost::home/
            --port=900 --password-file=1234
            --xml-output --device-id=
        """
        # idx = input("file-index64 [0]: ").strip() or 0
        # key = input("Search Keyword: ").strip() or ""
        # dst = input("Remote DST path: ").strip() or "/"
        args = [
            "--xml-output",
            "--search",
            f"--file-index64={idx}",
            # "--app-index64",
            self.tool.remote(dst),
        ]

        if key != "":
            args.append(f"--search-key={key}")

    def search_key(self):
        key = input("Search keyword: ").strip() or ""
        dst = input("Remote DST path: ").strip() or "/"
        args = [
            "--search",
            "--xml-output",
            self.tool.remote(dst),
        ]
        if key != "":
            args.append(f"--search-key={key}")

    def search_dirid(self, key: str = "", dst: str = "/"):
        # key = input("Search Keywoard : ").strip() or ""
        # dst = input("Remote DST path: ").strip() or "/"
        args = [
            "--xml-output",
            "--search",
            "--dirid",
            "--ref-id",
            self.tool.remote(dst),
        ]
        if key != "":
            args.append(f"--search-key={key}")

    def search_attrib(self, key: str = "", dst: str = "/"):
        #        key = input("Search Keywoard : ").strip() or ""
        #        dst = input("Remote DST path: ").strip() or "/"
        args = [
            "--xml-output",
            "--search",
            "--attrib",
            "--starred",
            self.tool.remote(dst),
        ]

        if key != "":
            args.append(f"--search-key={key}")

    def search_no_versions(self, key: str = "", dst: str = "/"):
        #        key = input("Search Keywoard : ").strip() or ""
        #        dst = input("Remote DST path: ").strip() or "/"
        args = [
            "--xml-output",
            "--search",
            "--no-versions",
            "--file",
            self.tool.remote(dst),
        ]
        if key != "":
            args.append(f"--search-key={key}")

    def search_previous_version(
        self, key: str = "", dst: str = "/", vr_limit: str = "1"
    ):
        #        vr_limit = input("Version to limit[INT]: ").strip() or "1"
        #        key = input("Search Keywoard : ").strip() or ""
        #        dst = input("Remote DST path: ").strip() or "/"
        args = [
            "--xml-output",
            "--search",
            f"--prv-versions={vr_limit}",
            "--file",
            self.tool.remote(dst),
        ]
        if key != "":
            args.append(f"--search-key={key}")

    def search_file(self):
        """
        ./idevsutil --search --file test5@localhost::home/
        --port=900 --password-file=1234 --xml-output --device-id=
        """
        key = input("Search Keywoard : ").strip() or ""
        dst = input("Remote DST to search: ").strip() or "/"
        args = [
            "--xml-output",
            "--search",
            "--file",
            self.tool.remote(dst),
        ]
        if key != "":
            args.append(f"--search-key={key}")

    def search_regx(
        self,
        v: int = 0,
        key: str = "",
        dst: str = "/",
        filesOnly: bool = False,
        foldersOnly: bool = False,
        toBeMatched: set[str] = set(),
    ):
        """
         It can be verified by passing destination or root both are valid
         Suppose /home/IDrive/EVS/TEST/ is the path and destination given is
            /home//TEST/-- should work as regular expression

        ./idevsutil --search --regx test5@localhost::home/home/*/TEST/
        --port=900 --password-file=1234 --xml-output --device-id=

        """
        # key = input("Regex Keyword: ").strip() or ""
        # dst = input("Remote DST to search: ").strip() or "/"
        dst += key

        args = [
            "--xml-output",
            "--search",
            "--regx",
            self.tool.remote(dst),
        ]

        if filesOnly:
            args.append("--file")

        if foldersOnly:
            args.append("--folder")

        out = self.tool.run(args, "search_regex")
        details = out.get("stderr", "").strip()
        details = out.get("stdout", "").strip() if details == "" else details

        itemsFoundInSearch = self._extract_fname(details)
        itemsToMatch = toBeMatched

        result = self.validate_search(itemsToMatch, itemsFoundInSearch)
        test_id = f"SEARCH-{v:03d}"
        description = "Search Trash"
        self._record(
            test_id=test_id,
            description=description,
            result=result,
            details=details,
            duration=out["duration"],
        )

    def search_lorder_torder(self):
        args = [
            "--xml-output",
            "--search",
            "--lorder",
            "--corder",
            "--torder",
            self.tool.remote(),
        ]

    def quick_search(self, dst: str = "/", rowid: int = 1):
        args = [
            "--xml-output",
            "--search",
            "--quick-search",
            "--search-criteria=2",
            "--file-index64=0",
            f"--rowid={rowid}",
            f"--o={self.run_dir}/o.txt",
            f"--e={self.run_dir}/e.txt",
            self.tool.remote(dst),
        ]
        r = self.tool.run(args, "quick_search")
        outfile = Path(self.run_dir).joinpath("o.txt")
        errfile = Path(self.run_dir).joinpath("e.txt")
        stdout = ""
        stderr = ""
        with outfile.open("r", encoding="utf-8") as f:
            stdout = f.read()
        with errfile.open("r", encoding="utf-8") as f:
            stderr = f.read()

        itemsFound = set()
        item = self.db.get_by_path(dst)
        itemsToMatchItems = self.db.list_children(
            item["uid"] if item is not None else None
        )
        itemsToMatch = set()

        for item in itemsToMatchItems:
            path = self.db.get_path_by_uid(item["uid"])
            if path is not None:
                itemsToMatch.add(path)

        if stdout != "":
            itemsFound = self._extract_fname(stdout)
        if len(itemsFound) > 0:
            result = self.validate_search(
                itemsToMatch=itemsToMatch, itemsFoundInSearch=itemsFound
            )
            print(result)

    def search_criteria2(self, key: str = "", dst: str = "/"):
        # key = input("Search Keywoard : ").strip() or ""
        # dst = input("Remote DST path: ").strip() or "/"
        args = [
            "--xml-output",
            "--search",
            "--search-criteria=2",
            self.tool.remote(dst),
        ]
        if key != "":
            args.append(f"--search-key={key}")

    def search_label(self, label: str, itemsToMatch, key: str = "", dst: str = "/"):
        # key = input("Label Keywoard : ").strip() or ""
        # dst = input("Remote DST path: ").strip() or "/"
        if key == "":
            print("Invalid Label")
            return
        args = [
            "--xml-output",
            "--search",
            f"--label={label}",
            self.tool.remote(dst),
        ]

        if key != "":
            args.append(f"--search-key={key}")

        out = self.tool.run(args, "search_label")
        details = out.get("stderr", "")
        details = out.get("stdout", "") if details == "" else details
        itemsFound = self._extract_fname(details)
        result = self.validate_search(itemsToMatch=set(), itemsFoundInSearch=itemsFound)

    def _extract_fname(self, stdout: str, pattern: str = r'fname="([^"]*)"') -> set:
        # pattern = r'fname="([^"]*)"'
        itemsFound = re.findall(pattern, stdout)
        _set = set()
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
            _set.add(data.strip())
        return _set

    def get_mto_items(self, seed: int):
        trash_items = self.db.get_all(table="trash", findAll=True)
        rng = random.Random(seed)

        folders_only = []
        files_only = []
        for item in trash_items:
            if int(item["is_folder"]):
                folders_only.append(item)
            if not int(item["is_folder"]):
                files_only.append(item)

        choice = rng.choice(["folder", "file"])
        toDelete: dict[str, Any] | None = None

        if choice == "folder" and len(folders_only) > 0:
            print("Folder is the Choice")
            toDelete = rng.choice(folders_only)

        if choice == "file" and len(files_only) > 0:
            print("File is the Choice")
            toDelete = rng.choice(files_only)

        return toDelete

    def create_fl_get_choice(
        self, name="MTO_list.txt", seed: int = 1234, table: str = "trash"
    ) -> dict[str, Any]:
        if self.db is None:
            raise ValueError("DB Not available")

        deleted_items = self.db.get_all(table=table)
        to_delete = []
        rng = random.Random(seed)

        choice = rng.choice(deleted_items)

        path = self.db.get_path_by_uid(
            choice["uid"],
            table=table,
            parent_id_ibtable=choice["parent_id_ibtable"] if table == "trash" else None,
        )
        if not int(choice["is_folder"]) and path is not None:
            path = path.rstrip("/")
        if path is not None:
            to_delete.append(path)

        fl: Path = self.run_dir / name
        with fl.open("w", encoding="utf-8") as f:
            for path in to_delete:
                f.writelines(path + "\n")
        return {"fl": fl, "choice": choice}

    def move_within(self, v: int, seed: int = 1234, mode: str = "move"):
        if self.db is None:
            raise ValueError("DB Not available")

        fl_name = "move_within.txt"
        if mode == "rename":
            fl_name = "rename_within.txt"
        data = self.create_fl_get_choice(name=fl_name, table="ibtable", seed=seed)
        fl = data["fl"]
        choice = data["choice"]
        path = self.db.get_path_by_uid(uid=choice["uid"])
        if path is None:
            raise ValueError("Selected Item not found in DB")

        args = ["--rename2", f"--files-from={fl}"]
        args.append("--xml-output")
        args.append(self.tool.remote())
        parent_id = None
        uid = choice["uid"]

        old_path = self.db.get_path_by_uid(uid=uid)
        if old_path is None:
            raise ValueError(f"Key {uid} not found")

        name = Path(old_path).name  # parent_id = NULL
        new_path = "/"
        log_name = f"move_withing_{v}"
        test_id = f"MOVE-WITHIN-{v:03d}"
        description = "Move within"

        if mode == "move":
            # move the file/folder to root
            new_path = "/" + name  # parent_id = NULL
            log_name = f"move_withing_{v}"
            description = f"Move item from {old_path} to {new_path}"

            self.db.move_within(uid=uid, new_parent_id=parent_id)

        if mode == "rename":
            # rename the file/folder chosen
            new_name = name + "_renamed"
            new_path = Path(old_path).parent.joinpath(new_name)
            log_name = f"rename_{v}"
            test_id = f"RENAME-{v}"
            description = f"Rename item from - {name} to {new_name}"

            self.db.rename(uid=uid, new_name=new_name)

        oldPaths = set()
        oldPaths.add(str(old_path))
        newPaths = set()
        newPaths.add(str(new_path))

        with Path(fl).open("w", encoding="utf-8") as f:
            f.write(f"--o={str(old_path).rstrip('/')}\n")
            f.write(f"--n={new_path}\n")

        r = self.tool.run(args, name=log_name)
        if r is None:
            raise ValueError("Move within CLI failed")
        out = r["stdout"]
        oldname_pattern = r'oldname="([^"]*)"'
        newname_pattern = r'newname="([^"]*)"'
        oldPathsInCloud = list(self._extract_fname(stdout=out, pattern=oldname_pattern))
        newPathsInCloud = list(self._extract_fname(stdout=out, pattern=newname_pattern))

        newItemsToCompare = set([line.rstrip("/") for line in newPathsInCloud])
        oldItemsToCompare = set([line.rstrip("/") for line in oldPathsInCloud])
        try:
            for path in newPaths:
                newItemsToCompare.remove(path.rstrip("/"))
            for path in oldPaths:
                oldItemsToCompare.remove(path.rstrip("/"))
        except Exception as e:
            print(e)

        result = {
            "expected": len(newPaths),
            "passed": False,
            "actual": len(newPathsInCloud),
        }

        if len(newItemsToCompare) == 0 and len(oldItemsToCompare) == 0:
            result["passed"] = True

        self._record(
            test_id=test_id,
            description=description,
            result=result,
            details=out,
            duration=r["duration"],
        )

    def copy_within(self, v: int, seed: int = 1234):
        data = self.create_fl_get_choice(
            name="copy_within.txt", table="ibtable", seed=seed
        )
        fl = data["fl"]
        choice = data["choice"]
        args = ["--copy-within"]
        args.append(f"--files-from={fl}")
        args.append("--xml-output")
        args.append(self.tool.remote())
        r = self.tool.run(args=args, name=f"copy_within_{v}")
        if r is None:
            raise ValueError("Copy Within Failed")
        if self.db is None:
            raise ValueError("DB Not available")
        copied_id = self.db._copy_subtree_within(
            choice["uid"], new_parent_id=None, copy_versions=True
        )
        if copied_id is None:
            raise ValueError(f"id {choice['uid']} not found")
        items = []
        path_dirs = {}
        new_uid = copied_id[choice["uid"]]
        choice = self.db.get_record(new_uid)
        if choice is None:
            raise ValueError(f"id {new_uid} not found")

        if int(choice["is_folder"]):
            children = self.db.list_children(choice["uid"])
            items.append(choice)
            items.extend(children)
        else:
            items.append(choice)

        for item in items:
            path = self.db.get_path_by_uid(uid=item["uid"])
            if path is not None:
                p = path.rstrip("/")
                if not int(item["is_folder"]):
                    p = str(Path(path).parent)
                if p not in path_dirs:
                    path_dirs[p] = [item]
                else:
                    path_dirs[p].append(item)

        for path, children in path_dirs.items():
            p = Path(path).name
            r = self.tool.auth_list(
                isSuiteRunning=True, remotePath=path, name=f"auth_list_{p}"
            )
            if r is None:
                raise ValueError("Auth List failed")
            names = self._extract_fname(stdout=r["stdout"])
            for item in children:
                name = item["name"]
                try:
                    names.remove(name)
                except Exception as e:
                    print("Key not found: ", e)

            status = "FAIL"
            if len(names) == 0:
                status = "PASS"
            test_id = f"copy_within_{v}"
            description = "copy within"
            self.results.append(
                Result(
                    test_id=test_id,
                    expected="",
                    actual="",
                    description=description,
                    status=status,
                    build=f"{self.tool.build.name} - {self.tool.build.release}",
                    details="",
                    duration=r["duration"],
                )
            )
            print(f"[{status}] {test_id} - {description}")

    def delete_from_trash(self, v: int, seed: int = 1234):
        data = self.create_fl_get_choice(name="delete_from_trash_list.txt", seed=seed)
        fl = data["fl"]
        choice = data["choice"]
        r = self.tool.delete_from_trash(
            isSuiteRunning=True, filelist=str(fl), name=f"delete_from_trash_{v}"
        )
        if r is None:
            raise ValueError("CLI Execution Failed")
        if self.db is None:
            raise ValueError("DB Not available")

        details = r.get("stdout", "").strip()  # if details == "" else details
        itemsDeletedWithServerRoot = self._extract_fname(details)
        itemsDeletedWithoutServerRoot: set[str] = set()
        itemsSupposedToBeDeleted: set[str] = set()

        children = self.db.get_all(table="trash")

        if int(choice["is_folder"]):
            path = self.db.get_path_by_uid(
                table="trash",
                uid=choice["uid"],
                parent_id_ibtable=choice["parent_id_ibtable"],
            )
            if path is not None:
                itemsSupposedToBeDeleted.add(path)

        for item in children:
            path = self.db.get_path_by_uid(
                table="trash",
                uid=choice["uid"],
                parent_id_ibtable=choice["parent_id_ibtable"],
            )
            if path is not None:
                if not int(item["is_folder"]):
                    path = path.rstrip("/")
                itemsSupposedToBeDeleted.add(path)

        self.db.delete_from_trash(uid=choice["uid"])

        if int(self.tool.env.dedup) == 1:
            for item in itemsDeletedWithServerRoot:
                parts = item.split("/")[2:]
                p = "/" + "/".join(parts)
                itemsDeletedWithoutServerRoot.add(p)

        itemsToCompare = (
            itemsDeletedWithoutServerRoot
            if int(self.tool.env.dedup) == 1
            else itemsDeletedWithServerRoot
        )

        for item in itemsSupposedToBeDeleted:
            try:
                itemsToCompare.remove(item)
            except Exception as e:
                print(f"Key Not found: {e}", item)

        result = {
            "expected": len(itemsSupposedToBeDeleted),
            "passed": False,
            "actual": len(itemsDeletedWithServerRoot),
        }

        if len(itemsToCompare) == 0:
            result["passed"] = True

        test_id = f"DELETE-FROM-TRASH-{v:03d}"
        description = "Delete Item from Trash"

        self._record(
            test_id=test_id,
            description=description,
            result=result,
            details=details,
            duration=r["duration"],
        )

    def move_to_original(self, v: int, seed: int = 1234):
        data = self.create_fl_get_choice(name="MTO_list.txt", seed=seed)
        fl = data["fl"]
        choice = data["choice"]

        r = self.tool.move_to_original(
            isSuiteRunning=True, filelist=str(fl), name=f"move_to_original_{v}"
        )
        if r is not None and self.db is not None:
            details = r.get("stdout", "").strip()  # if details == "" else details

            itemsDeletedWithServerRoot = self._extract_fname(details)
            itemsDeletedWithoutServerRoot: set[str] = set()
            itemsSupposedToBeMoved: set[str] = set()

            children = []

            if not int(choice["is_folder"]):
                self.db.restore_subtree_from_trash(
                    uid=choice["uid"], new_parent_id=choice["parent_id_ibtable"]
                )
                item = self.db.get(uid=choice["uid"])
                if item is not None:
                    children.append(item)
            else:
                self.db.restore_subtree_from_trash(uid=choice["uid"])
                item = self.db.get(uid=choice["uid"])
                _children = self.db.list_children(parent_id=choice["uid"])
                if item is not None:
                    children.append(item)
                if _children is not None:
                    children.extend(_children)

            if int(choice["is_folder"]):
                path = self.db.get_path_by_uid(choice["uid"])
                if path is not None:
                    itemsSupposedToBeMoved.add(path)

            for item in children:
                path = self.db.get_path_by_uid(item["uid"])

                if path is not None:
                    if not int(item["is_folder"]):
                        path = path.rstrip("/")
                    itemsSupposedToBeMoved.add(path)

            if int(self.tool.env.dedup) == 1:
                for item in itemsDeletedWithServerRoot:
                    parts = item.split("/")[2:]
                    p = "/" + "/".join(parts)
                    itemsDeletedWithoutServerRoot.add(p)

            itemsToCompare = (
                itemsDeletedWithoutServerRoot
                if int(self.tool.env.dedup) == 1
                else itemsDeletedWithServerRoot
            )

            for item in itemsSupposedToBeMoved:
                try:
                    itemsToCompare.remove(item)
                except Exception as e:
                    print(f"Key Not found: {e}", item)

            result = {
                "expected": len(itemsSupposedToBeMoved),
                "passed": False,
                "actual": len(itemsDeletedWithServerRoot),
            }

            if len(itemsToCompare) == 0:
                result["passed"] = True

            test_id = f"MOVE-TO-ORIGINAL-{v:03d}"
            description = "Move to Original from trash"
            self._record(
                test_id=test_id,
                description=description,
                result=result,
                details=details,
                duration=r["duration"],
            )

    def validate_search(self, itemsToMatch: set, itemsFoundInSearch: set) -> dict:
        _set = itemsToMatch
        expected = len(_set)
        actual = len(itemsFoundInSearch)

        for item in itemsFoundInSearch:
            try:
                _set.remove(item.strip())
            except Exception as e:
                print(f"Key not found <==>: {item}", e)
        passed: bool = False
        if len(_set) == 0:
            passed = True

        return {"expected": expected, "passed": passed, "actual": actual}

    def run_full_suite(self) -> bool:
        self.results.clear()
        self.tool.isRegression = True

        print("\n" + "#" * 90)
        print("SEARCH REGRESSION SUITE")
        print("#" * 90)
        print(f"Build: {self.tool.build.name} / {self.tool.build.release}")

        self.search_simple(v=1, filesOnly=False, foldersOnly=False)
        self.search_simple(v=2, filesOnly=True, foldersOnly=False)

        if not int(self.tool.env.dedup):
            self.search_simple(v=3, filesOnly=False, foldersOnly=True)

        self.search_trash(toBeMatched=set(), v=4, expected=0)

        deletedItemsToMatch = self.delete_items(v=5, seed=12022024)

        # time.sleep(5)

        self.search_trash(
            toBeMatched=set(deletedItemsToMatch), v=6, expected=len(deletedItemsToMatch)
        )

        deletedItemsToMatch = self.delete_items(v=7, seed=14011986)

        # time.sleep(5)

        self.search_trash(
            toBeMatched=set(deletedItemsToMatch), v=8, expected=len(deletedItemsToMatch)
        )

        self.search_recent_files(v=9, recent=10)

        self.move_to_original(v=10, seed=9611)

        self.delete_from_trash(v=11, seed=8928)

        if not int(self.tool.env.dedup):
            self.copy_within(v=12, seed=9611)
            self.move_within(v=13, seed=9611, mode="move")
            self.move_within(v=14, seed=8928, mode="rename")

        # self.search_all()
        # self.search_file_index64()

        return self.finish()

    def finish(self) -> bool:
        passed = sum(r.status == "PASS" for r in self.results)
        failed = sum(r.status == "FAIL" for r in self.results)
        total = len(self.results)

        self.run_dir.mkdir(parents=True, exist_ok=True)

        json_path = self.run_dir / "search_results.json"
        csv_path = self.run_dir / "search_results.csv"

        json_path.write_text(
            json.dumps([asdict(r) for r in self.results], indent=2),
            encoding="utf-8",
        )

        with csv_path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(
                f,
                fieldnames=[
                    "test_id",
                    "description",
                    "status",
                    "expected",
                    "actual",
                    "build",
                    "details",
                    "duration",
                    "retry",
                ],
            )
            writer.writeheader()
            for result in self.results:
                writer.writerow(asdict(result))

        overall = "PASS" if failed == 0 and total > 0 else "FAIL"

        print("\n" + "=" * 90)
        print(f"SEARCH SUITE RESULT  : {overall}")
        print(f"TOTAL                : {total}")
        print(f"PASS                 : {passed}")
        print(f"FAIL                 : {failed}")
        print(f"CSV                  : {csv_path}")
        print(f"JSON                 : {json_path}")
        print("=" * 90)

        return overall == "PASS"

    def menu(self):
        while True:
            print("\n" + "=" * 80)
            print("SEARCH SUITE")
            print("=" * 80)
            print(" 1. Search")
            print(" 2. --trash")
            print(" 3. --all")
            print(" 4. --file-index64=0 --app-index64")
            print(" 5. --dirid re-fid")
            print(" 6. --attrib --starred")
            print(" 7. --no-versions --file")
            print(" 8. --prv-version=1 --file")
            print(" 9. --search-key")
            print("10. --lorder --torder")
            print("11. --search-criteria=2")
            print("12. --file only ")
            print("13. --rowid --limit")
            print("14. --fld-rowid --rowid --limit")
            print("15. --search-by-passing-destination-at-the-folder")
            print("16. --dedup-search")
            print("17. --dedup-search2")
            print("18. --fileindex-last")
            print("19. --label")
            print("20. --regx search")
            print("21. RUN FULL SEARCH SUITE")
            print("22. Quick Search")
            print(" 0. Back")
            c = input("\n SEARCH > ").strip()
            if c == "0":
                return
            elif c == "1":
                self.search_simple()
            elif c == "2":
                self.search_trash()
            elif c == "3":
                self.search_all()
            elif c == "4":
                self.search_file_index64()
            elif c == "5":
                self.search_dirid()
            elif c == "6":
                self.search_attrib()
            elif c == "7":
                self.search_no_versions()
            elif c == "8":
                self.search_previous_version()
            elif c == "9":
                self.search_key()
            elif c == "10":
                self.search_lorder_torder()
            elif c == "11":
                self.search_criteria2()
            elif c == "12":
                self.search_file()
            elif c == "20":
                self.search_regx()
            elif c == "21":
                self.run_full_suite()
            elif c == "22":
                self.quick_search()
            else:
                return
