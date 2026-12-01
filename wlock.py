"""跨进程写闸（Carter 2026-12-01 22:20）。

为什么要它：`live/p.db` 上同时有 `notify_daemon`（每轮写 candidates/watermarks）和
`serve`（POST 写 tasks/audit_log）。`busy_timeout` 只决定"等多久"，不决定"谁先写"——
交替写不会报错，但读者可能拿到**混合轮次的快照**。所以用一把显式的文件锁当闸：
抢不到就不要写，并给出可判的错误（而不是等 5 秒后抛异常）。

实现：Windows 用 `msvcrt.locking(LK_NBLCK)`，POSIX 用 `fcntl.flock(LOCK_EX|LOCK_NB)`。
两者都是**进程退出/句柄关闭时自动释放**的 OS 级锁，不会留下"僵尸锁文件"。
锁文件本身可以长期存在，锁的是文件里的一个字节。
"""
from __future__ import annotations

import os
import pathlib

if os.name == "nt":                      # pragma: no cover - 平台分支
    import msvcrt
else:                                    # pragma: no cover
    import fcntl


class WriteLock:
    """独占写闸。`acquire()` 立即返回 True/False（不排队）。"""

    def __init__(self, path: str | pathlib.Path, timeout: float = 1.0):
        self.path = pathlib.Path(path)
        self.timeout = timeout
        self._fh = None

    def acquire(self, wait_s: float | None = None) -> bool:
        """wait_s=0 立即返回（默认）；>0 时在预算内重试——写事务只有几毫秒，
        短预算能把"可判的 503"大幅换成"成功"，同时仍然远低于 Carter 定的 1 秒上限。"""
        import time
        budget = self.timeout if wait_s is None else wait_s
        deadline = time.monotonic() + max(0.0, budget)
        while True:
            if self._try_once():
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.005)

    def _try_once(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path, "a+b")
        try:
            if os.name == "nt":
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return False
        self._fh = fh
        return True

    def release(self) -> None:
        fh, self._fh = self._fh, None
        if fh is None:
            return
        try:
            if os.name == "nt":
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        finally:
            fh.close()

    def __enter__(self) -> "WriteLock":
        if not self.acquire():
            raise TimeoutError(f"write_lock_busy {self.path}")
        return self

    def __exit__(self, *exc) -> None:
        self.release()


def try_acquire(path: str | pathlib.Path, wait_s: float = 0.0) -> WriteLock | None:
    lock = WriteLock(path, timeout=wait_s)
    return lock if lock.acquire(wait_s) else None
