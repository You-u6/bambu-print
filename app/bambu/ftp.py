"""通过 990 端口 FTPS 上传 .3MF 到打印机。

拓竹打印机使用“隐式 FTPS”（连上 990 端口就先加密），并且要求数据连接
复用控制连接的 TLS 会话，否则会报 522 session reuse required。
Python 自带的 ftplib 默认是显式 FTPS，这里做了两个小补丁。

局域网协议：只在家里的网络中使用，不经过拓竹云。
"""

from __future__ import annotations

import ftplib
import logging
import socket
import ssl
from pathlib import Path
from typing import Callable

LOGGER = logging.getLogger("bambu")


class UploadError(RuntimeError):
    """message 是给普通用户看的中文说明。"""


class _ImplicitFTP_TLS(ftplib.FTP_TLS):
    """990 端口隐式 FTPS + TLS 会话复用。"""

    def connect(self, host="", port=0, timeout=-999, source_address=None):  # type: ignore[override]
        if host:
            self.host = host
        if port > 0:
            self.port = port
        if timeout != -999:
            self.timeout = timeout
        self.sock = socket.create_connection(
            (self.host, self.port),
            self.timeout,
            source_address=source_address,
        )
        self.af = self.sock.family
        self.sock = self.context.wrap_socket(self.sock, server_hostname=self.host)
        self.file = self.sock.makefile("r", encoding=self.encoding)
        self.welcome = self.getresp()
        return self.welcome

    def ntransfercmd(self, cmd, rest=None):  # type: ignore[override]
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        if self._prot_p:
            conn = self.context.wrap_socket(
                conn,
                server_hostname=self.host,
                session=self.sock.session,
            )
        return conn, size


def _connect_ftp(ip: str, access_code: str, timeout: int = 15) -> _ImplicitFTP_TLS:
    context = ssl._create_unverified_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    ftp = _ImplicitFTP_TLS(context=context)
    ftp.encoding = "utf-8"
    ftp.connect(ip, 990, timeout=timeout)
    ftp.login("bblp", access_code)
    ftp.prot_p()
    ftp.set_pasv(True)
    ftp.timeout = 120
    ftp.sock.settimeout(120)
    ftp.voidcmd("TYPE I")
    return ftp


def _remote_size(ip: str, access_code: str, remote_path: str) -> int | None:
    """用一次新的只读 FTP 连接核对文件大小。"""
    ftp = None
    try:
        ftp = _connect_ftp(ip, access_code, timeout=15)
        size = ftp.size(remote_path)
        return int(size) if size is not None else None
    except Exception:
        LOGGER.exception("核对打印机上的文件大小失败")
        return None
    finally:
        if ftp is not None:
            try:
                ftp.close()
            except Exception:
                pass


def upload_file(
    *,
    ip: str,
    access_code: str,
    local_path: Path,
    remote_name: str,
    remote_dir: str = "",
    progress: Callable[[int, int], None] | None = None,
) -> str:
    """上传文件，返回打印机上的相对路径，例如 "cache/abc.3mf"。

    progress(已发送字节, 总字节) 用来更新网页进度条。
    """
    if not local_path.exists():
        raise UploadError("本地文件不存在，请重新上传")
    total = local_path.stat().st_size
    if total <= 0:
        raise UploadError("这个文件是空的，请重新选择 3MF 文件")

    remote_dir = str(remote_dir or "").strip().strip("/")
    remote_path = f"{remote_dir}/{remote_name}" if remote_dir else remote_name
    ftp: _ImplicitFTP_TLS | None = None
    sent = 0
    stage = "connect"

    try:
        ftp = _connect_ftp(ip, access_code, timeout=15)
        stage = "upload"

        last_reported = -1

        def _report() -> None:
            nonlocal last_reported
            percent = int(sent * 100 / total) if total else 0
            if progress and percent != last_reported:
                last_reported = percent
                progress(min(sent, total), total)

        data_conn = ftp.transfercmd(f"STOR {remote_path}")
        try:
            with local_path.open("rb") as fh:
                while True:
                    block = fh.read(64 * 1024)
                    if not block:
                        break
                    data_conn.sendall(block)
                    sent += len(block)
                    _report()
        finally:
            # 拓竹的 vsftpd 对 TLS 数据连接直接 close 时经常不返回 226，
            # 先 shutdown 再 close，避免已上传成功却被判成超时。
            try:
                data_conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                data_conn.close()
            except Exception:
                pass

        if sent != total:
            raise UploadError("文件只发送了一部分，请检查 Wi-Fi 后重试")

        stage = "finalize"
        ftp.sock.settimeout(30)
        try:
            ftp.voidresp()
        except (socket.timeout, TimeoutError) as exc:
            LOGGER.warning("FTPS 上传已完成，但等待最终确认超时；开始核对远端文件大小")
            try:
                ftp.close()
            except Exception:
                pass
            ftp = None
            if _remote_size(ip, access_code, remote_path) == total:
                if progress:
                    progress(total, total)
                LOGGER.info("FTPS 远端文件大小与本地一致，按上传成功处理")
                return remote_path
            raise UploadError(
                "文件已经上传，但打印机没有确认完成。请检查打印机存储空间后再试。"
            ) from exc

        if progress:
            progress(total, total)
        return remote_path
    except ftplib.error_perm as exc:
        text = str(exc)
        LOGGER.warning("FTPS 权限错误：%s", text)
        if text.startswith("530"):
            raise UploadError("打印机拒绝了登录，请检查访问码是否正确") from exc
        if text.startswith("550"):
            raise UploadError(
                "打印机拒绝保存文件。可能是存储卡已满、文件太大，或打印机正在忙。"
            ) from exc
        raise UploadError("打印机没有接受这个文件，请确认文件是 Bambu Studio 导出的已切片 3MF") from exc
    except ssl.SSLError as exc:
        LOGGER.warning("FTPS TLS 错误：%s", exc)
        raise UploadError("文件传输的加密连接失败，请确认打印机已开启仅局域网模式和开发者模式") from exc
    except (socket.timeout, TimeoutError) as exc:
        LOGGER.warning("FTPS 超时：阶段=%s，已发送=%s/%s 字节", stage, sent, total)
        if stage == "connect":
            raise UploadError("连接打印机的文件服务超时，请检查 IP、Wi-Fi 和局域网模式") from exc
        raise UploadError("上传到打印机超时，请检查 Wi-Fi 信号后重试") from exc
    except (ConnectionRefusedError, OSError) as exc:
        LOGGER.warning("FTPS 连接错误：%s", exc)
        raise UploadError("连不上打印机的文件服务（990 端口），请检查 IP 和局域网模式") from exc
    finally:
        if ftp is not None:
            try:
                ftp.close()
            except Exception:
                pass


def remote_url(remote_path: str) -> str:
    """project_file 的 url 必须是三个斜杠的空主机形式。"""
    return "ftp:///" + remote_path.lstrip("/")


def human_ftp_error(exc: Exception) -> str:
    if isinstance(exc, UploadError):
        return str(exc)
    return "文件上传到打印机失败，请稍后重试"
