"""CLI エントリポイント。"""

from __future__ import annotations

import argparse
import logging
import sys
import warnings
from pathlib import Path

from fantia_downloader import __version__
from fantia_downloader.client import FantiaClient
from fantia_downloader.crawler import DEFAULT_MAX_PAGES, iter_fanclub_post_ids
from fantia_downloader.downloader import PostDownloader
from fantia_downloader.errors import AuthenticationError, StructureError
from fantia_downloader.util import load_session_id_from_file, parse_session_id


def _shared_parser() -> argparse.ArgumentParser:
    """各サブコマンドで共通のオプション。"""
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="デバッグログを出力する",
    )
    parser.add_argument(
        "--cookies-file",
        type=Path,
        help="認証ファイル（Netscape cookies.txt または _session_id 値）",
    )
    parser.add_argument(
        "-c",
        "--cookie",
        help=argparse.SUPPRESS,  # 非推奨。シェル履歴に残るため非表示
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path("downloads"),
        help="保存先ディレクトリ (default: downloads)",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=2,
        help="メディア同時ダウンロード数 (default: 2)",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=0.5,
        help="リクエスト間隔秒 (default: 0.5)",
    )
    parser.add_argument(
        "--include-thumb",
        action="store_true",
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
    return parser


def build_parser() -> argparse.ArgumentParser:
    shared = _shared_parser()
    parser = argparse.ArgumentParser(
        prog="fantia-downloader",
        description="Fantia のファンクラブ投稿画像を一括ダウンロードする",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    sub = parser.add_subparsers(dest="command", required=True)

    fanclub = sub.add_parser(
        "fanclub",
        parents=[shared],
        help="ファンクラブ単位で一括ダウンロードする",
    )
    fanclub.add_argument("fanclub_id", help="ファンクラブ ID")
    fanclub.add_argument(
        "-l",
        "--limit",
        type=int,
        default=None,
        help="処理する投稿数の上限",
    )
    fanclub.add_argument(
        "--max-pages",
        type=int,
        default=DEFAULT_MAX_PAGES,
        help=f"一覧ページの上限 (default: {DEFAULT_MAX_PAGES})",
    )

    post = sub.add_parser(
        "post",
        parents=[shared],
        help="単一投稿をダウンロードする",
    )
    post.add_argument("post_id", help="投稿 ID")

    return parser


def resolve_session_id(args: argparse.Namespace) -> str:
    if args.cookies_file:
        return load_session_id_from_file(args.cookies_file)
    if args.cookie:
        warnings.warn(
            "-c/--cookie は非推奨である。シェル履歴に残るため "
            "--cookies-file を使うこと。",
            DeprecationWarning,
            stacklevel=2,
        )
        logging.warning(
            "-c/--cookie は非推奨である。--cookies-file の使用を推奨する。"
        )
        return parse_session_id(args.cookie)
    raise SystemExit(
        "認証情報が必要である。--cookies-file に cookies.txt または "
        "_session_id を書いたファイルを指定すること。"
    )


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(message)s",
    )

    session_id = resolve_session_id(args)
    output_dir: Path = args.output
    if not args.dry_run:
        output_dir.mkdir(parents=True, exist_ok=True)

    try:
        with FantiaClient(session_id, request_interval=args.interval) as client:
            client.ensure_session()
            downloader = PostDownloader(
                client,
                output_dir,
                concurrency=args.concurrency,
                include_thumb=args.include_thumb,
                save_metadata=not args.no_metadata,
                dry_run=args.dry_run,
            )

            if args.command == "post":
                downloader.process_post(str(args.post_id))
            elif args.command == "fanclub":
                for post_id in iter_fanclub_post_ids(
                    client,
                    str(args.fanclub_id),
                    limit=args.limit,
                    max_pages=args.max_pages,
                ):
                    try:
                        downloader.process_post(post_id)
                    except AuthenticationError:
                        raise
                    except Exception:
                        logging.exception("投稿 %s の処理に失敗した", post_id)
                        downloader.stats.failed += 1
            else:
                parser.error(f"未知のコマンド: {args.command}")

            downloader.plan.log_summary()
            stats = downloader.stats
            logging.info(
                "完了: posts=%s downloaded=%s skipped_existing=%s "
                "skipped_locked=%s unknown_visibility=%s "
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
            if stats.unknown_visibility:
                logging.warning(
                    "未知の visible_status が %s 件ある。"
                    "サイト仕様変更の可能性がある",
                    stats.unknown_visibility,
                )
            return 1 if (stats.failed or stats.failed_permanent) else 0
    except AuthenticationError as exc:
        logging.error("認証エラーのため停止する: %s", exc)
        return 2
    except StructureError as exc:
        logging.error("構造エラーのため停止する: %s", exc)
        return 3


if __name__ == "__main__":
    sys.exit(main())
