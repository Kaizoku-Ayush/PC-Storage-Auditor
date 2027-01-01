"""The before-and-after report of one cleanup."""
import json
import os
from datetime import datetime

from ..report import human
from ..store import Store

STATUS = {"completed": "Finished", "cancelled": "Stopped by you",
          "stopped": "Stopped because of a problem", "interrupted": "Cut off",
          "running": "Running"}


def files(n: int) -> str:
    return f"{n:,} file{'' if n == 1 else 's'}"


def build(store: Store, number: int) -> str:
    c, items = store.cleanup(number), store.cleanup_items(number)
    groups = {s: [i for i in items if i["state"] == s]
              for s in ("moved", "skipped", "uncertain", "not reached")}
    size = {s: sum(i["allocated"] for i in g) for s, g in groups.items()}
    out = [f"PC STORAGE AUDITOR: CLEANUP {number}",
           f"{datetime.fromtimestamp(c['started']):%d %b %Y, %H:%M}. {STATUS[c['status']]}."]
    if c["note"]:
        out.append(c["note"])
    out += ["", f"You confirmed              {files(len(items))}",
            f"Moved to the Recycle Bin   {files(len(groups['moved']))}, {human(size['moved'])}",
            f"Skipped                    {files(len(groups['skipped']))}",
            f"Not reached                {files(len(groups['not reached']))}"]
    if groups["uncertain"]:
        out.append(f"CHECK THESE YOURSELF       {files(len(groups['uncertain']))}")
    out.append("")
    before, after = json.loads(c["before"] or "{}"), json.loads(c["after"] or "{}")
    for drive in before:
        b, a = before[drive], after.get(drive)
        if a is None:
            continue
        out += [f"{drive}                before        after",
                f"  Free space    {human(b['free']):>10}   {human(a['free']):>10}",
                f"  Recycle Bin   {human(b['bin_size']):>10}   {human(a['bin_size']):>10}", ""]
    out += ["Moving files to the Recycle Bin does not free space by itself. About",
            f"{human(size['moved'])} is freed when you empty the Recycle Bin. Until then you can "
            "restore any file", "from it in Windows, unless Windows clears old items itself (Storage Sense, in Settings).",
            "Free space also changes as other programs run.",
            ""]
    for title, state in (("CHECK THESE YOURSELF", "uncertain"), ("Skipped", "skipped"),
                         ("Not reached", "not reached"), ("Moved to the Recycle Bin", "moved")):
        if groups[state]:
            out += [title, "-" * len(title)]
            for i in groups[state]:
                out.append(f"  {human(i['allocated']):>9}  {i['path']}")
                if i["reason"]:
                    out.append(f"             {i['reason']}")
                if i["bin_path"]:
                    out.append(f"             now {os.path.basename(i['bin_path'])}")
            out.append("")
    return "\n".join(out)
