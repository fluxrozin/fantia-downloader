"""エラー分類。"""

from __future__ import annotations


class FantiaError(Exception):
    """fantia-downloader の基底例外。"""


class AuthenticationError(FantiaError):
    """認証失敗。処理を停止すべき。"""


class PermanentDownloadError(FantiaError):
    """再試行しても成功しない失敗（404 など）。"""


class RetryableDownloadError(FantiaError):
    """一時的失敗（429 / 5xx など）。"""


class CsrfError(FantiaError):
    """CSRF トークン関連の失敗。"""


class StructureError(FantiaError):
    """HTML / API 構造が想定と異なる。"""
