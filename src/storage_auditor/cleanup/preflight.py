"""Every check made on one file immediately before it may be moved."""
import os
import stat

from .. import winfs
from ..approvals import CLOUD, Approvals
from ..classifier import HIGH, REVIEW, Classifier, Places
from ..policy import Policy, is_within, norm
from ..store import Store
from . import bin as recycle_bin

_NEVER = 2**63 - 1


class Preflight:
    def __init__(self, store: Store, policy: Policy, places: Places, now_ns: int):
        self._store, self._policy = store, policy
        self._approvals = Approvals(store, policy)
        self._classifier = Classifier(places, policy, now_ns)
        self._groups, self._space = {}, recycle_bin.Space()

    def problem(self, decision_id: int) -> tuple[dict | None, str | None]:
        """(the approval, why it can't be moved or None)"""
        approval = self._approvals.approval(decision_id)
        if approval is None:
            return None, "It is not approved."
        # Approval still valid: file unchanged, no links, allowed drive, not excluded, not last copy.
        why = self._approvals.why_lapsed(approval)
        if why:
            return approval, why
        path, f = approval["path"], self._approvals.scanned(approval)
        if norm(os.path.realpath(winfs.extended(path))) != norm(path):
            return approval, "Its path now leads somewhere else."
        if not any(is_within(path, r["path"]) for r in self._store.roots(f["scan_id"])):
            return approval, "It is outside the scanned folders."
        return approval, self._reclassified(approval, f) or self._movable(path, f)

    def _reclassified(self, approval, f) -> str | None:
        """Apply the rules again to the file as it is now."""
        path = approval["path"]
        st, folder = winfs.lstat(path), os.path.dirname(path)
        verdict = self._classifier.classify(
            path, mtime_ns=st.st_mtime_ns, ctime_ns=st.st_ctime_ns, attrs=st.st_file_attributes,
            reparse_tag=st.st_reparse_tag, cloud_only=winfs.is_cloud_only(st.st_file_attributes),
            group_newest_ns=self._newest_alongside(folder),
            folder_has_libraries=any(n.lower().endswith(".dll") for n in os.listdir(folder)))
        reason = self._classifier.explain(verdict)
        if verdict.classification not in (HIGH, REVIEW):
            return f"It is now {verdict.classification}: {reason}"
        if f["classification"] == HIGH and verdict.classification != HIGH:
            return f"It now needs your review again: {reason}"
        if verdict.synced and CLOUD not in approval["accepted"]:
            return "It is in OneDrive, and you were not shown the warning about that."
        return None

    def _movable(self, path, f) -> str | None:
        if winfs.lstat(path).st_file_attributes & stat.FILE_ATTRIBUTE_READONLY:
            return "It is marked read-only."
        busy = winfs.in_use(path)
        if busy is None:
            return "Windows does not allow it to be moved."
        return "It is in use by a program." if busy else recycle_bin.problem(
            path, f["size"], self._space)

    def _newest_alongside(self, folder) -> int:
        """Newest change anywhere in the file's top-level temporary folder, read from disk now."""
        temp = self._classifier.temp_root(folder)
        if not temp or norm(folder) == temp:
            return 0
        top = os.path.join(temp, os.path.relpath(norm(folder), temp).split("\\")[0])
        if top not in self._groups:
            self._groups[top] = self._newest_in(top)
        return self._groups[top]

    @staticmethod
    def _newest_in(top) -> int:
        newest, pending = 0, [top]
        try:
            while pending:
                with os.scandir(winfs.extended(pending.pop())) as entries:
                    for e in entries:
                        st = e.stat(follow_symlinks=False)
                        if winfs.is_link(st.st_file_attributes, st.st_reparse_tag):
                            continue
                        if e.is_dir(follow_symlinks=False):
                            pending.append(winfs.strip_prefix(e.path))
                        else:
                            newest = max(newest, st.st_mtime_ns, st.st_ctime_ns)
        except OSError:
            return _NEVER  # an unreadable folder may hide recent files
        return newest
