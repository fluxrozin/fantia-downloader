# fantia-downloader

Fantia のファンクラブ投稿画像を一括ダウンロードする Python CLI である。

ブラウザ拡張ではなく CLI を本体としている。理由はファンクラブ単位の長時間・大量ダウンロードでは再開・差分スキップ・レート制限を制御しやすいためである。取得できるのは、指定したアカウントで閲覧権限があるコンテンツのみである。

## 必要環境

- Python 3.12+
- [uv](https://github.com/astral-sh/uv)（推奨）
- Fantia にログイン済みの `_session_id`（ファイル経由）

## インストール

```bash
uv sync
```

## 認証情報の用意

1. ブラウザで [Fantia](https://fantia.jp) にログインする
2. Cookie `_session_id` を次のいずれかのファイルに保存する
   - Netscape 形式の `cookies.txt`
   - `_session_id` の値だけを書いたテキストファイル
3. `--cookies-file` でそのパスを渡す

```bash
# 例: 値だけのファイル
echo YOUR_SESSION_ID > cookies.txt
```

`-c/--cookie` は非推奨である（シェル履歴・プロセス一覧に残る）。

`_session_id` は期限切れになる。認証エラーが続く場合は値を取り直すこと。

## 使い方

ファンクラブ一括:

```bash
uv run fantia-downloader fanclub 12345 --cookies-file cookies.txt
```

取得計画のみ（ダウンロードしない）:

```bash
uv run fantia-downloader fanclub 12345 --cookies-file cookies.txt --dry-run
```

投稿数を制限:

```bash
uv run fantia-downloader fanclub 12345 --cookies-file cookies.txt -l 10
```

単一投稿:

```bash
uv run fantia-downloader post 67890 --cookies-file cookies.txt
```

主なオプション:

| オプション | 説明 |
|---|---|
| `--cookies-file` | 認証ファイル（必須推奨） |
| `-o/--output` | 保存先（default: `downloads`） |
| `--concurrency` | メディア同時ダウンロード数（default: 2） |
| `--interval` | リクエスト間隔秒（default: 0.5） |
| `--max-pages` | 一覧ページ上限（fanclub のみ, default: 500） |
| `--dry-run` | 取得計画のみ表示 |
| `--include-thumb` | 投稿サムネイルも保存する |
| `--no-metadata` | `metadata.json` を書かない |
| `-v/--verbose` | デバッグログ |

## 保存先の例

```text
downloads/
  {fanclub_id}_{fanclub_name}/
    {post_id}_{post_title}/
      metadata.json
      {content_id}_{photo_id}.jpg
```

既存ファイルはスキップする（簡易差分）。`.part` へ書いたあと atomic rename する。

## 仕組みの概要

公開ドキュメント化されたファンクラブ一括取得 API は確認できておらず、既存ツールと同様に投稿一覧 HTML と Web 内部 API を組み合わせている。

1. `--cookies-file` から `_session_id` を読む
2. トップページから CSRF を取得してセッションを確認する
3. `/fanclubs/{id}/posts?page=N` の HTML から投稿 ID を収集する（最大ページ・重複集合で終了）
4. `/api/v1/posts/{id}` から `post_contents` を取得する（CSRF は再利用。403 時のみ再取得して 1 回再試行）
5. 写真ギャラリー・ブログ内画像を保存する
6. `visible_status` は `visible` / 既知の権限不足 / 未知 に分けて記録する

## 注意

- 非公開の Web 内部 API を利用している。仕様変更で動作しなくなる可能性がある
- 利用規約・著作権を守ること。再配布は行わないこと
- サーバー負荷を避けるため、間隔と同時接続数を極端に上げないこと
- 未知の `visible_status` が増えた場合はサイト変更のサインとして確認すること
