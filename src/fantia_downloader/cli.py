"""CLI エントリポイント。"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from fantia_downloader import __version__
from fantia_downloader.archive_db import ArchiveDb
from fantia_downloader.auth import (
    cookies_output_path,
    default_cookies_path,
    resolve_session_id,
    save_session_id,
)
from fantia_downloader.browser_cookies import supported_browsers
from fantia_downloader.client import FantiaClient
from fantia_downloader.config import (
    default_config_path,
    load_config,
    write_example_config,
)
from fantia_downloader.crawler import DEFAULT_MAX_PAGES, iter_fanclub_post_ids
from fantia_downloader.downloader import PostDownloader, warn_if_legacy_layout
from fantia_downloader.errors import (
    AuthenticationError,
    CsrfError,
    FantiaError,
    PermanentDownloadError,
    RetryableDownloadError,
    StructureError,
)
from fantia_downloader.migrate import migrate_output_tree
from fantia_downloader.output_lock import OutputLock, OutputLockError
from fantia_downloader.urls import DownloadTarget, TargetKind, parse_cli_targets
from fantia_downloader.util import is_fatal_io_error


def positive_int(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("1以上を指定すること")
    return parsed


def nonnegative_float(value: str) -> float:
    parsed = float(value)
    if parsed < 0:
        raise argparse.ArgumentTypeError("0以上を指定すること")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    default_cookies = default_cookies_path()
    default_config = default_config_path()
    parser = argparse.ArgumentParser(
        prog="fantia-downloader",
        description=(
            "Fantia のファンクラブ投稿画像を一括ダウンロードする。"
            " 第一引数には Fantia URL を渡す。"
            " `migrate` サブコマンドで旧レイアウトを移行できる。"
        ),
        epilog=(
            "例:\n"
            "  fantia-downloader https://fantia.jp/fanclubs/12345\n"
            "  fantia-downloader https://fantia.jp/fanclubs/12345 --cookies-from-browser firefox --save-cookies\n"
            "  fantia-downloader https://fantia.jp/posts/67890 --dry-run\n"
            "  fantia-downloader --verify https://fantia.jp/fanclubs/12345\n"
            "  fantia-downloader migrate -o downloads --dry-run\n"
            "  fantia-downloader --init-config\n"
            "  fantia-downloader fanclub 12345\n"
            "  fantia-downloader post 67890"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="デバッグログを出力する",
    )
    parser.add_argument(
        "--config",
        type=Path,
        help=f"設定ファイルのパス (default: {default_config})",
    )
    parser.add_argument(
        "--init-config",
        action="store_true",
        help=f"サンプル設定ファイルを {default_config} に作成して終了する",
    )
    parser.add_argument(
        "--cookies-file",
        type=Path,
        help=(
            "認証ファイル（Netscape cookies.txt または _session_id 値）。"
            f" 省略時は環境変数・設定・{default_cookies} の順で探す。"
            " '-' で標準入力"
        ),
    )
    browsers = ", ".join(supported_browsers())
    parser.add_argument(
        "--cookies-from-browser",
        metavar="BROWSER[:PROFILE]",
        help=(
            "ログイン済みブラウザから fantia.jp の _session_id を取得する"
            f"（例: chrome, firefox, chrome:Profile 1）。対応: {browsers}。"
            " 要: uv sync --extra browser"
        ),
    )
    parser.add_argument(
        "--save-cookies",
        action="store_true",
        help=(
            "ログイン確認後に _session_id を cookies ファイルへ保存する。"
            " 保存先は環境変数 FANTIA_COOKIES_FILE、設定の cookies_file、"
            f"なければ {default_cookies}。"
            " --cookies-from-browser と併用する。既存ファイルは上書きする。"
            " --verify とは同時に使えない"
        ),
    )
    parser.add_argument(
        "-c",
        "--cookie",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="保存先ディレクトリ (default: 設定ファイルまたは downloads)",
    )
    parser.add_argument(
        "--database",
        type=Path,
        default=None,
        help="SQLite 索引パス (default: 設定または output/fantia-archive.sqlite)",
    )
    parser.add_argument(
        "--deep-check",
        action="store_true",
        help="既存ファイルにも HEAD でリモート更新を確認する（既定はしない）",
    )
    parser.add_argument(
        "--concurrency",
        type=positive_int,
        default=None,
        help="メディア同時ダウンロード数 (default: 設定ファイルまたは 2)",
    )
    parser.add_argument(
        "--interval",
        type=nonnegative_float,
        default=None,
        help="リクエスト間隔秒 (default: 設定ファイルまたは 0.5)",
    )
    parser.add_argument(
        "--include-thumb",
        action="store_true",
        default=None,
        help="投稿サムネイルも保存する",
    )
    parser.add_argument(
        "--no-metadata",
        action="store_true",
        help="metadata.json を書かない",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="ダウンロードせず取得計画のみ表示する",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="DB 上の完了ファイルの size/sha256 を検証する（ダウンロードはしない）",
    )
    parser.add_argument(
        "-l",
        "--limit",
        type=positive_int,
        default=None,
        help="ファンクラブ処理時の投稿数上限（--verify 時は検証件数上限）",
    )
    parser.add_argument(
        "--max-pages",
        type=positive_int,
        default=None,
        help=(
            "ファンクラブ一覧ページの上限 "
            f"(default: 設定ファイルまたは {DEFAULT_MAX_PAGES})"
        ),
    )
    parser.add_argument(
        "targets",
        nargs="*",
        metavar="TARGET",
        help=(
            "Fantia URL（fanclubs / posts）。"
            "互換として fanclub <id> / post <id> も可"
        ),
    )
    return parser


def build_migrate_parser() -> argparse.ArgumentParser:
    default_config = default_config_path()
    parser = argparse.ArgumentParser(
        prog="fantia-downloader migrate",
        description="旧ディレクトリレイアウトを安定IDレイアウトへ移行し DB に登録する。",
    )
    parser.add_argument(
        "--config",
        type=Path,
        help=f"設定ファイルのパス (default: {default_config})",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="対象の出力ディレクトリ (default: 設定または downloads)",
    )
    parser.add_argument(
        "--database",
        type=Path,
        default=None,
        help="SQLite 索引パス (default: 設定または output/fantia-archive.sqlite)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="移動せず計画のみ表示する",
    )
    parser.add_argument(
        "--hash",
        action="store_true",
        help="移行時にファイルの sha256 を計算して DB に保存する",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="デバッグログを出力する",
    )
    return parser


def _run_target(
    downloader: PostDownloader,
    client: FantiaClient,
    target: DownloadTarget,
    *,
    limit: int | None,
    max_pages: int,
) -> None:
    logging.info("対象: %s (%s %s)", target.source, target.kind.value, target.id)
    if target.kind == TargetKind.POST:
        downloader.process_post(target.id)
        return

    for post_id in iter_fanclub_post_ids(
        client,
        target.id,
        limit=limit,
        max_pages=max_pages,
    ):
        try:
            downloader.process_post(post_id, expected_fanclub_id=target.id)
        except AuthenticationError:
            raise
        except StructureError:
            raise
        except (PermanentDownloadError, RetryableDownloadError) as exc:
            logging.error("投稿 %s の処理に失敗した: %s", post_id, exc)
            downloader.stats.failed += 1
        except OSError as exc:
            if is_fatal_io_error(exc):
                raise
            logging.error("投稿 %s の I/O 失敗: %s", post_id, exc)
            downloader.stats.failed += 1


def _run_verify(
    downloader: PostDownloader,
    targets: list[DownloadTarget],
    *,
    limit: int | None,
) -> int:
    if not targets:
        downloader.verify_media(limit=limit)
    else:
        remaining = limit
        for target in targets:
            if remaining is not None and remaining <= 0:
                break
            if target.kind == TargetKind.FANCLUB:
                before = downloader.stats.verified_ok + downloader.stats.verified_mismatch
                downloader.verify_media(fanclub_id=target.id, limit=remaining)
                used = (
                    downloader.stats.verified_ok
                    + downloader.stats.verified_mismatch
                    - before
                )
                if remaining is not None:
                    remaining -= used
            else:
                downloader.verify_media(post_id=target.id, limit=1)
                if remaining is not None:
                    remaining -= 1

    logging.info(
        "verify 完了: ok=%s mismatch=%s",
        downloader.stats.verified_ok,
        downloader.stats.verified_mismatch,
    )
    return 1 if downloader.stats.verified_mismatch else 0


def main_migrate(argv: list[str]) -> int:
    parser = build_migrate_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(message)s",
    )
    try:
        config = load_config(args.config)
    except ValueError as exc:
        logging.error("設定ファイルの読み込みに失敗した: %s", exc)
        return 1

    output_dir = args.output or config.output or Path("downloads")
    database = args.database if args.database is not None else config.database
    journal_mode = config.sqlite_journal_mode or "wal"

    try:
        if args.dry_run:
            stats = migrate_output_tree(
                output_dir,
                db_path=database,
                journal_mode=journal_mode,
                dry_run=True,
                compute_hash=args.hash,
            )
        else:
            with OutputLock(output_dir):
                stats = migrate_output_tree(
                    output_dir,
                    db_path=database,
                    journal_mode=journal_mode,
                    dry_run=False,
                    compute_hash=args.hash,
                )
    except OutputLockError as exc:
        logging.error("%s", exc)
        return 1
    except OSError as exc:
        logging.error("migrate に失敗した: %s", exc)
        return 1
    except RuntimeError as exc:
        logging.error("migrate に失敗した: %s", exc)
        return 1
    logging.info(
        "migrate 完了: posts_moved=%s files_moved=%s media_indexed=%s "
        "skipped=%s errors=%s dry_run=%s",
        stats.posts_moved,
        stats.files_moved,
        stats.media_indexed,
        stats.skipped,
        stats.errors,
        args.dry_run,
    )
    return 1 if stats.errors else 0


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] == "migrate":
        return main_migrate(raw[1:])

    parser = build_parser()
    args = parser.parse_args(raw)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(message)s",
    )
    if not args.verbose:
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)

    if args.init_config:
        try:
            path = write_example_config(args.config)
        except FileExistsError as exc:
            logging.error("%s。上書きしない。", exc)
            return 1
        logging.info("サンプル設定を作成した: %s", path)
        logging.info(
            "cookies.txt を同じディレクトリに置き、output などを編集すること。"
        )
        return 0

    if args.cookies_file is not None and args.cookies_from_browser is not None:
        parser.error(
            "--cookies-file と --cookies-from-browser は同時に指定できない"
        )
    if args.save_cookies and args.verify:
        parser.error("--save-cookies は --verify と同時に使えない")

    if not args.targets and not args.verify:
        parser.error(
            "TARGET（Fantia URL など）を指定すること。"
            " --init-config / migrate / --verify も可。"
        )

    try:
        config = load_config(args.config)
    except ValueError as exc:
        logging.error("設定ファイルの読み込みに失敗した: %s", exc)
        return 1

    targets: list[DownloadTarget] = []
    if args.targets:
        try:
            targets = parse_cli_targets(list(args.targets))
        except ValueError as exc:
            parser.error(str(exc))

    output_dir = args.output or config.output or Path("downloads")
    database = args.database if args.database is not None else config.database
    journal_mode = config.sqlite_journal_mode or "wal"
    concurrency = args.concurrency if args.concurrency is not None else (
        config.concurrency if config.concurrency is not None else 2
    )
    interval = args.interval if args.interval is not None else (
        config.interval if config.interval is not None else 0.5
    )
    max_pages = args.max_pages if args.max_pages is not None else (
        config.max_pages if config.max_pages is not None else DEFAULT_MAX_PAGES
    )
    include_thumb = (
        True
        if args.include_thumb
        else (config.include_thumb if config.include_thumb is not None else False)
    )
    save_metadata = False if args.no_metadata else (
        config.save_metadata if config.save_metadata is not None else True
    )
    hash_max_bytes = config.hash_max_bytes
    check_remote_meta = bool(args.deep_check)

    warn_if_legacy_layout(output_dir)

    if args.verify:
        try:
            with OutputLock(output_dir):
                with ArchiveDb(
                    output_dir,
                    db_path=database,
                    journal_mode=journal_mode,
                ) as db:
                    downloader = PostDownloader(
                        client=None,  # type: ignore[arg-type]
                        output_dir=output_dir,
                        archive_db=db,
                        dry_run=True,
                    )
                    return _run_verify(downloader, targets, limit=args.limit)
        except OutputLockError as exc:
            logging.error("%s", exc)
            return 1
        except OSError as exc:
            logging.error("verify に失敗した: %s", exc)
            return 1

    try:
        session_id, source = resolve_session_id(
            cookies_file=args.cookies_file,
            cookies_from_browser=args.cookies_from_browser,
            cookie=args.cookie,
            config_cookies_file=config.cookies_file,
        )
    except (AuthenticationError, OSError, ValueError) as exc:
        logging.error("%s", exc)
        return 2

    logging.info("認証情報のソース: %s", source)
    logging.info("保存先: %s", output_dir)
    if database is not None:
        logging.info("DB: %s", database)

    try:
        with FantiaClient(session_id, request_interval=interval) as client:
            client.ensure_session()
            if args.save_cookies:
                cookies_path = cookies_output_path(config.cookies_file)
                replaced = save_session_id(cookies_path, session_id)
                if replaced:
                    logging.info("cookies を上書き保存した: %s", cookies_path)
                else:
                    logging.info("cookies を保存した: %s", cookies_path)
            if args.dry_run:
                with ArchiveDb(
                    output_dir,
                    db_path=database,
                    journal_mode=journal_mode,
                    readonly=True,
                ) as db:
                    downloader = PostDownloader(
                        client,
                        output_dir,
                        db,
                        concurrency=concurrency,
                        include_thumb=include_thumb,
                        save_metadata=save_metadata,
                        dry_run=True,
                        hash_max_bytes=hash_max_bytes,
                        check_remote_meta=check_remote_meta,
                    )
                    for target in targets:
                        _run_target(
                            downloader,
                            client,
                            target,
                            limit=args.limit,
                            max_pages=max_pages,
                        )
                    downloader.plan.log_summary()
                    return 0

            with OutputLock(output_dir):
                with ArchiveDb(
                    output_dir,
                    db_path=database,
                    journal_mode=journal_mode,
                ) as db:
                    downloader = PostDownloader(
                        client,
                        output_dir,
                        db,
                        concurrency=concurrency,
                        include_thumb=include_thumb,
                        save_metadata=save_metadata,
                        dry_run=False,
                        hash_max_bytes=hash_max_bytes,
                        check_remote_meta=check_remote_meta,
                    )

                    try:
                        for target in targets:
                            _run_target(
                                downloader,
                                client,
                                target,
                                limit=args.limit,
                                max_pages=max_pages,
                            )
                    finally:
                        downloader.write_viewers()

                    downloader.plan.log_summary()
                    stats = downloader.stats
                    logging.info(
                        "完了: posts=%s downloaded=%s skipped_existing=%s "
                        "権限不足スキップ=%s 期限切れスキップ=%s "
                        "unknown_visibility=%s "
                        "failed=%s failed_permanent=%s dry_run=%s",
                        stats.posts,
                        stats.downloaded,
                        stats.skipped_existing,
                        stats.skipped_locked,
                        stats.skipped_expired,
                        stats.unknown_visibility,
                        stats.failed,
                        stats.failed_permanent,
                        False,
                    )
                    if stats.skipped_locked:
                        logging.info(
                            "権限不足スキップ %s 件は visible_status が閲覧不可の content である",
                            stats.skipped_locked,
                        )
                    if stats.skipped_expired:
                        logging.info(
                            "期限切れスキップ %s 件は visible_status が expired の content である",
                            stats.skipped_expired,
                        )
                    if stats.unknown_visibility:
                        logging.warning(
                            "未知の visible_status が %s 件ある。"
                            "サイト仕様変更の可能性がある",
                            stats.unknown_visibility,
                        )
                    return 1 if (stats.failed or stats.failed_permanent) else 0
    except KeyboardInterrupt:
        logging.error("中断された")
        return 130
    except OutputLockError as exc:
        logging.error("%s", exc)
        return 1
    except AuthenticationError as exc:
        logging.error("認証エラーのため停止する: %s", exc)
        return 2
    except CsrfError as exc:
        logging.error("CSRF エラーのため停止する: %s", exc)
        return 2
    except StructureError as exc:
        logging.error("構造エラーのため停止する: %s", exc)
        return 3
    except FantiaError as exc:
        logging.error("処理を停止する: %s", exc)
        return 1
    except (OSError, ValueError) as exc:
        logging.error("処理を停止する: %s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
