# fantia-downloader

Fantia のファンクラブ投稿画像を一括ダウンロードする Python CLI である。

ブラウザ拡張ではなく CLI を本体としている。理由はファンクラブ単位の長時間・大量ダウンロードでは再開・差分スキップ・レート制限を制御しやすいためである。取得できるのは、指定したアカウントで閲覧権限があるコンテンツのみである。

## 必要環境

- Python 3.12+
- [uv](https://github.com/astral-sh/uv)（推奨）
- Fantia にログイン済みの `_session_id`

## インストール

```bash
uv sync
# ブラウザから Cookie を読む場合
uv sync --extra browser
```

## 認証情報の渡し方

`_session_id` はアカウントへのフルアクセスと同等である。優先順位は次のとおりである。

1. `--cookies-from-browser` または `--cookies-file PATH`（`-` で標準入力）※同時指定不可
2. 環境変数 `FANTIA_COOKIES_FILE`
3. 設定ファイルの `cookies_file`
4. デフォルトファイル
   - Windows: `%APPDATA%\fantia-downloader\cookies.txt`
   - その他: `~/.config/fantia-downloader/cookies.txt`
5. 環境変数 `FANTIA_SESSION_ID`
6. `-c/--cookie`（**非推奨**。シェル履歴・プロセス一覧に残る）

### ブラウザから取得（推奨）

ログイン済みのブラウザから直接 `_session_id` を読む（`uv sync --extra browser` が必要）。

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --cookies-from-browser firefox
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --cookies-from-browser chrome
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --cookies-from-browser "chrome:Profile 1"
```

対応ブラウザ例: `chrome`, `chromium`, `edge`, `brave`, `firefox`, `opera`, `opera-gx`, `vivaldi`, `librewolf`, `arc`。

注意:

- 対象ブラウザで [Fantia](https://fantia.jp) にログイン済みであること
- Windows の Chrome / Edge 系は App-Bound 暗号化のため Cookie を直接読めないことが多い。**firefox** または `cookies.txt` を使うこと
- Firefox は比較的取りやすく、ブラウザ起動中でも取得できることが多い
- プロファイル指定（`BROWSER:PROFILE`）は Chromium 系のみ対応である（`/` や `..` は拒否する）

失敗する場合は、次の「ファイルの用意」で cookies.txt を渡すこと。

### ファイルの用意

1. ブラウザで [Fantia](https://fantia.jp) にログインする
2. Cookie `_session_id` を次のいずれかの形式で保存する
   - Netscape 形式の `cookies.txt`（推奨。拡張で fantia.jp のみエクスポート可）
   - `_session_id` の値だけを書いたテキストファイル
3. デフォルトパスに置くか、`--cookies-file` / `FANTIA_COOKIES_FILE` で渡す

```bash
# 値だけのファイル例（デフォルトパスへ）
# Windows PowerShell:
#   New-Item -ItemType Directory -Force "$env:APPDATA\fantia-downloader"
#   Set-Content "$env:APPDATA\fantia-downloader\cookies.txt" "YOUR_SESSION_ID"
mkdir -p ~/.config/fantia-downloader
echo YOUR_SESSION_ID > ~/.config/fantia-downloader/cookies.txt
chmod 600 ~/.config/fantia-downloader/cookies.txt
```

Windows でも他ユーザーから読めないよう、ファイルのアクセス権を制限すること。

### 運用上の注意

- cookies ファイルを git・共有フォルダ・クラウド同期の公開領域に置かない
- `_session_id` をチャットや Issue に貼らない
- 期限切れ時はブラウザ再ログインのうえ再エクスポートする
- `FANTIA_SESSION_ID` は子プロセスや CI ログに漏れやすい。常用はファイル方式を推奨する

## 設定ファイル

常用する保存先や cookies パスは TOML 設定に書ける。秘密そのもの（`_session_id`）は書かず、ファイルパスだけを書く。

場所:

- Windows: `%APPDATA%\fantia-downloader\config.toml`
- その他: `~/.config/fantia-downloader/config.toml`

サンプル作成:

```bash
uv run fantia-downloader --init-config
```

例:

```toml
cookies_file = "cookies.txt"
# UNC はスラッシュ推奨（"\fantia" の \f が制御文字になるため）
output = "//192.168.1.10/evs/fantia-download"
concurrency = 2
interval = 0.5
max_pages = 500
include_thumb = false
save_metadata = true
```

相対パスは `config.toml` と同じディレクトリ基準である。CLI 引数は設定より優先する。

Windows パス注意: 二重引用符 `"..."` 内では `\f` `\n` などがエスケープになる。UNC は `//server/share/path` か、単引用符リテラル `'\\server\share\path'` を使うこと。

`--config PATH` で別ファイルを指定できる。

## 使い方

Fantia の URL をそのまま渡す（推奨）:

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345
uv run fantia-downloader https://fantia.jp/posts/67890
uv run fantia-downloader https://fantia.jp/fanclubs/12345/posts --dry-run
```

複数 URL も可:

```bash
uv run fantia-downloader \
  https://fantia.jp/fanclubs/12345 \
  https://fantia.jp/posts/67890
```

デフォルト cookies があればパス省略可。明示する場合:

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --cookies-file cookies.txt
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --cookies-from-browser chrome
```

環境変数:

```bash
export FANTIA_COOKIES_FILE=~/.config/fantia-downloader/cookies.txt
uv run fantia-downloader https://fantia.jp/fanclubs/12345

# またはセッション値（補助用）
export FANTIA_SESSION_ID=YOUR_SESSION_ID
uv run fantia-downloader https://fantia.jp/fanclubs/12345
```

投稿数を制限:

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 -l 10
```

互換（旧形式）:

```bash
uv run fantia-downloader fanclub 12345
uv run fantia-downloader post 67890
```

主なオプション:

| オプション               | 説明                                                                         |
| ------------------------ | ---------------------------------------------------------------------------- |
| `--config`               | 設定ファイルのパス                                                           |
| `--init-config`          | サンプル設定を作成して終了                                                   |
| `--cookies-file`         | 認証ファイル（`-` で標準入力）。省略時は上記優先順位で解決                   |
| `--cookies-from-browser` | ログイン済みブラウザから `_session_id` を取得（`--cookies-file` と同時不可） |
| `-o/--output`            | 保存先（default: 設定または `downloads`）                                    |
| `--concurrency`          | メディア同時ダウンロード数（default: 設定または 2）                          |
| `--interval`             | リクエスト間隔秒（default: 設定または 0.5）                                  |
| `--max-pages`            | 一覧ページ上限（default: 設定または 500）                                    |
| `--dry-run`              | 取得計画のみ表示（DB は読み取り専用）                                        |
| `--verify`               | DB 上の完了ファイルの size/sha256 を検証（ダウンロードなし）                 |
| `--database`             | SQLite 索引のパス（未指定時は `output/fantia-archive.sqlite`）               |
| `--deep-check`           | 既存ファイルにも HEAD でリモートメタを確認する                               |
| `--include-thumb`        | 投稿サムネイルも保存する                                                     |
| `--no-metadata`          | `metadata.json` を書かない                                                   |
| `-v/--verbose`           | デバッグログ                                                                 |

サブコマンド:

```bash
uv run fantia-downloader migrate -o downloads --dry-run
uv run fantia-downloader migrate -o downloads
uv run fantia-downloader migrate -o downloads --hash   # 移行時に sha256 も計算
uv run fantia-downloader migrate -o downloads --database C:/local/archive.sqlite
uv run fantia-downloader --verify -o downloads
```

## 保存先の例

```text
downloads/
  fantia-archive.sqlite
  fanclub_{fanclub_id}/
    post_{post_id}/
      metadata.json          # media に local_filename / relative_path を含む
      {content_id}_{photo_id}.jpg
```

差分判定は SQLite 索引と実ファイルの存在・サイズ・source_url（クエリ除去後）で行う。タイトル変更でもパスは変わらない。手動削除時は再ダウンロードする。`--verify` で SHA 不一致は `corrupt` になり次回再取得対象になる。SHA 未登録なら検証時に計算して保存する。

旧レイアウト `{fanclub_id}_{name}/{post_id}_{title}/` がある場合は `migrate` で移行すること。

NAS にメディアを置く場合は、設定で `database` をローカルに分離し、DB を NAS に置くなら `sqlite_journal_mode = "delete"` を推奨する。既存ファイルへの HEAD 確認は `--deep-check` 指定時のみ行う。

## 仕組みの概要

公開ドキュメント化されたファンクラブ一括取得 API は確認できておらず、既存ツールと同様に投稿一覧 HTML と Web 内部 API を組み合わせている。

1. 上記の優先順位で `_session_id` を解決する
2. トップページから CSRF を取得し、`/api/v1/me` でログインを確認する
3. `/fanclubs/{id}/posts?page=N` の HTML から投稿カード内の投稿 ID を収集する（最大ページ・重複集合で終了）
4. `/api/v1/posts/{id}` から `post_contents` を取得する（CSRF は再利用。403 時のみ再取得して 1 回再試行）
5. 写真ギャラリー・ブログ内画像・ファイル添付（動画含む）を安定IDパスへ保存し、DB にメタ／sha256 を記録する
6. `visible_status` は `visible` / 既知の権限不足 / 未知（欠落含む）に分けて記録する

## 注意

- **非公式の自動化ツールである。** Fantia の利用規約で許可されていない可能性がある。アカウント制限・BAN などのリスクを理解したうえで、自己責任で使うこと
- 非公開の Web 内部 API を利用している。仕様変更で動作しなくなる可能性がある
- 利用規約・著作権を守ること。再配布は行わないこと
- サーバー負荷を避けるため、間隔と同時接続数を極端に上げないこと
- 未知の `visible_status` が増えた場合はサイト変更のサインとして確認すること
