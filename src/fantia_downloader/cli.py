"""CLI エントリポイント。"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from fantia_downloader import __version__
from fantia_downloader.auth import default_cookies_path, resolve_session_id
from fantia_downloader.browser_cookies import supported_browsers
from fantia_downloader.client import FantiaClient
from fantia_downloader.config import (
    default_config_path,
    load_config,
    write_example_config,
)
from fantia_downloader.crawler import DEFAULT_MAX_PAGES, iter_fanclub_post_ids
from fantia_downloader.downloader import PostDownloader
from fantia_downloader.errors import (
    AuthenticationError,
    CsrfError,
    FantiaError,
    StructureError,
)
from fantia_downloader.urls import DownloadTarget, TargetKind, parse_cli_targets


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
        ),
        epilog=(
            "例:\n"
            "  fantia-downloader https://fantia.jp/fanclubs/12345\n"
            "  fantia-downloader https://fantia.jp/fanclubs/12345 --cookies-from-browser chrome\n"
            "  fantia-downloader https://fantia.jp/posts/67890 --dry-run\n"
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
        "-l",
        "--limit",
        type=positive_int,
        default=None,
        help="ファンクラブ処理時の投稿数上限",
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
        except Exception:
            logging.exception("投稿 %s の処理に失敗した", post_id)
            downloader.stats.failed += 1


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(message)s",
    )
    # 署名付き CDN URL などが冗長に出ないようにする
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

    if not args.targets:
        parser.error("TARGET（Fantia URL など）を指定すること。--init-config も可。")

    try:
        config = load_config(args.config)
    except ValueError as exc:
        logging.error("設定ファイルの読み込みに失敗した: %s", exc)
        return 1

    try:
        targets = parse_cli_targets(list(args.targets))
    except ValueError as exc:
        parser.error(str(exc))

    output_dir = args.output or config.output or Path("downloads")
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

    try:
        if not args.dry_run:
            output_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logging.error("出力ディレクトリを作成できなかった: %s", exc)
        return 1

    try:
        with FantiaClient(session_id, request_interval=interval) as client:
            client.ensure_session()
            downloader = PostDownloader(
                client,
                output_dir,
                concurrency=concurrency,
                include_thumb=include_thumb,
                save_metadata=save_metadata,
                dry_run=args.dry_run,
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
            stats = downloader.stats
            logging.info(
                "完了: posts=%s downloaded=%s skipped_existing=%s "
                "権限不足スキップ=%s unknown_visibility=%s "
                "failed=%s failed_permanent=%s dry_run=%s",
                stats.posts,
                stats.downloaded,
                stats.skipped_existing,
                stats.skipped_locked,
                stats.unknown_visibility,
                stats.failed,
                stats.failed_permanent,
                args.dry_run,
            )
            if stats.skipped_locked:
                logging.info(
                    "権限不足スキップ %s 件は visible_status が閲覧不可の content である",
                    stats.skipped_locked,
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
