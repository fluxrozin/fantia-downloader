# fantia-downloader

[English](#english) · [日本語](#日本語)

## English

### Introduction

fantia-downloader is a Python command-line tool that saves Fantia fanclub posts the signed-in account is already allowed to read. One run keeps gallery images, blog text, and attachments, including video, then builds a self-contained HTML viewer for that fanclub. Opening `index.html` needs no server.

Fantia does not publish a bulk-export API this tool can call. The crawler reads post-list HTML and the same internal web API the site uses in the browser, with that account's `_session_id` cookie. A run can save only posts the account can open.

The product is a CLI. A fanclub archive is a long run over a large number of files, and resume, incremental skip, and request pacing sit next to the archive index. A later run fetches new posts and files that are missing or no longer match the index.

Directories use numeric IDs only. Renaming a post or a fanclub does not move files. The fanclub folder is the whole reading experience: body, images, and video from `index.html`. The SQLite index can live apart from the media, so the files can sit on a NAS while the database stays on a local disk.

The implementation targets Python 3.12 or newer. HTTP is [httpx](https://www.python-httpx.org/), image thumbnails use Pillow, and reading cookies from a browser is an optional extra built on [rookiepy](https://github.com/thewh1teagle/rookie). The archive index is SQLite from the standard library.

This is an unofficial tool. The notes at the end cover terms, copyright, and request pacing.

### Features

#### Each part of a post is kept in a form you can read later

- A photo gallery is saved as individual images. The gallery-wide ZIP `download_uri` stays outside the save set.
- A blog keeps its body and the images inside that body. A Quill Delta `comment` is flattened to plain text, and each image position remains in the text as `[image:{file_id}]`.
- The post lead is stored as content id `post-body` and placed first. The viewer hides that internal id.
- File attachments cover images, video, and other files. A `file` category item is saved even when it has no extension.
- The post thumbnail is saved only with `--include-thumb` or `include_thumb = true`.

#### The second run fetches the difference

- The source of truth is the file on disk plus a SQLite row. Skip checks are file existence, size, and `source_url` with the query string removed.
- Title changes do not change directory names. Deleting a file by hand makes the next run fetch that file again.
- `--deep-check` is the switch that compares ETag, Last-Modified, and Content-Length with HEAD and fetches again when the remote metadata changed.
- On a refetch, a row marked `ok` whose file still matches sends the stored ETag and Last-Modified. A 304 response leaves the local bytes in place.
- Media bytes are streamed to a `.part` file, `fsync`ed, then replaced onto the final name. The body is not held in memory. An empty body and a Content-Length mismatch are rejected, and a failed attempt deletes the `.part` file.
- sha256 is computed while the stream is written. `hash_max_bytes` can omit that hash for files above a chosen size.
- A fatal I/O error such as a full disk cancels queued downloads and stops the batch. A single post failure, including a failure after retries, is counted and the fanclub walk continues. An authentication error or a response-structure error stops the whole run.
- Ctrl+C still rebuilds viewers for fanclubs that were already saved.
- One process owns a given output directory. The lock is non-blocking (`msvcrt` on Windows, `fcntl` elsewhere). A second process exits before it can write the index.
- The default media concurrency is 2, and the default gap before starting a request is 0.5 seconds. The gap lock covers request start only, so reading a body does not block the next start.
- HTTP 429 honors `Retry-After` and holds later requests until that deadline. HTTP 5xx and transport errors retry with exponential backoff, capped at 30 seconds, up to 3 attempts.
- General requests time out at 60 seconds. A media download times out at 600 seconds.
- The CSRF token is reused. A 403 from the API refreshes the token and retries that call once.
- List pages yield post ids from HTML. An empty page, a repeated id, or `--max-pages` ends the list, so a repeated id cannot walk forever. Body text and file URLs come from the post API. A post whose `fanclub_id` does not match the fanclub being crawled stops the run.

#### A finished file can be checked later

- `--verify` does not download. It re-reads size and sha256 for rows already stored. A mismatch becomes `corrupt`, a missing file becomes `missing`, and the next normal run fetches those rows again. A missing sha256 is computed and stored on the spot.
- Passing a URL limits verification to that fanclub or that post. Verification does not use the cookie.
- `--dry-run` prints the plan only. The database is read-only, and the viewer is left untouched. When the database file does not exist yet, the estimate uses a private in-memory database.
- The index records the absolute output path and refuses a database bound to a different directory. A schema version other than the one this build expects also fails at startup.

#### Losing access, or a later edit, does not drop the local map

- After a plan ends, files already on disk remain in `metadata.json` as `local_only`.
- Body text present in the current response is stored as `text_source: current`. Body text the response no longer includes is carried forward from the previous `metadata.json` as `text_source: retained`.
- A previous post title is appended to `title_history`. A previous content title or body is appended to `contents[].revisions`, oldest first. An empty previous value is omitted. Fetching the same value again does not add another entry. `recorded_at` is the time this tool noticed the difference, which is separate from the time the author edited the post.
- Content that is not visible this time, and that leaves neither a file nor body text, is recorded in `skipped_contents`. Those entries are not downloaded. `locked` and `expired` are known states. A growing `unknown` count is the signal that the site's status values may have changed.
- URLs written to disk and URLs written to logs have the query string removed. Signed tokens are not kept.

#### The fanclub folder is the viewer

- Open `index.html` in a browser. No server is required. Viewer.js and Plyr ship in `viewer/vendor/`, and the page does not fetch them from the network.
- A list of thousands of posts draws only the rows on screen.
- Search matches post id, title, tags, and the full body. Previous titles and previous bodies are included. The search string drops image markers and collapses whitespace. The body shown on screen is the full text in `viewer/post_{id}.js`, with previous text folded under "previous title" and "previous body".
- The list is newest first, with a heading per month. The same timestamp is ordered by descending post id. A date that cannot be parsed goes to the trailing "no date" group. Dates are shown in Japan time, as in `2025年7月30日(水)`, including when the API sends a string such as `Mon, 01 Jan 2024 00:00:00 +0900`.
- Clicking an image opens the original file in Viewer.js. The wheel zooms, and the overlay shows the file name, byte size, and pixel size. Left and right move between images. Esc or a click on the backdrop closes it.
- Videos sit in the same thumbnail row. Clicking one plays that file alone in Plyr, in a frame that matches the video's aspect ratio. Space toggles play and pause while the player is focused. `.mp4`, `.m4v`, and `.webm` play. `.mov` is attempted, and a failure offers "open file". `.mkv`, `.avi`, `.wmv`, `.mpeg`, and `.mpg` state up front that in-page playback is unavailable and open through the associated application. A video thumbnail is created only when `ffmpeg` is on `PATH`. Otherwise the viewer shows a placeholder.
- List, grid, and inline images use a JPEG thumbnail whose long edge is 480 pixels. The original file is shown only in the lightbox.
- A post whose known body and known files are all present is marked `complete`. `locked`, `local_only`, and retained text still count as present when the bytes or the text are actually there. A block that exists only in `skipped_contents`, with neither file nor text, withholds the mark, as does a listed file that is absent from disk. The mark is per post, shown beside the date in the list and beside the date and media count in the body.
- Tags are rendered above the body and filter the list when clicked. The like count from `likes_count` is shown as a chip such as `★4`. A post whose `metadata.json` does not have these fields yet omits them.
- The address `#post_67890` reopens that post. The post id in the body links to `https://fantia.jp/posts/{id}` in a new tab. Search matches the post id too.
- `texts.json` sits beside `index.html` and lists titles and per-content title plus body in the same order as the viewer. Previous titles stay in `title_history`, previous content in `revisions`. Empty titles and whitespace-only bodies are omitted, including a title of `post-body`. Expired, locked, unknown, and retained content stays even without a body, and carries `kind`. Entries that exist only in `skipped_contents` are added in the same order. An id already present in `contents` is not repeated.
- An unchanged post reuses its existing post script and thumbnails, so a rebuild does not redo that work. `index.html`, `texts.json`, and post scripts are written to a temporary file, `fsync`ed, then replaced. Unused thumbnail files and post scripts are pruned.
- Copying the fanclub folder moves the viewer with it. Deleting `viewer/` is repaired by the next download or by `migrate`.
- A post without `metadata.json` is left out of the list. `--no-metadata` leaves the viewer with nothing to build. `--dry-run` does not write `index.html` or `texts.json`. `viewer/` is not a post directory, and `migrate` does not register it as media. Windows `Thumbs.db` and `ehthumbs.db` are ignored the same way.

#### Requests and paths stay inside a narrow boundary

- A media URL must be HTTPS, and the host must be `fantia.jp` or a subdomain. Loopback, private, link-local, multicast, reserved, and unspecified addresses are rejected.
- Each redirect target is checked before the next connection. The chain stops at 5 redirects.
- An HTML or JSON `Content-Type` is not written as media. When the type is missing or `application/octet-stream`, the first chunk is inspected and an HTML-like or JSON-like body is rejected.
- A redirect to a sign-in page is an authentication failure.
- An output path must stay under the output root. Symbolic links are rejected.
- File names are sanitized. A name that is too long is shortened to the ids plus a hash. A colliding media key or output path is a structure error and stops the run.
- The `_session_id` value is never written to the log. A cookie file is written so only the current user can read and write it. A symlink at the cookie destination is refused. Saving the cookie file under the current directory produces a warning, because that tree is easy to commit or to share.
- Reading cookies from a browser is optional and needs `uv sync --extra browser`. A profile name containing `/` or `..` is rejected.
- The cookie is resolved in this order: a CLI flag, `FANTIA_COOKIES_FILE`, `cookies_file` in the config, the default `cookies.txt`, `FANTIA_SESSION_ID`, then the deprecated `-c` / `--cookie`.
- Requests send a User-Agent that names this tool.

#### The index can live apart from the media

- Media can sit on a share while the SQLite file stays on a local disk.
- The default journal mode is WAL, with `synchronous=NORMAL`. Putting the database on SMB should use `sqlite_journal_mode = "delete"`, which also sets `synchronous=FULL`. WAL and SMB are a poor match.
- `busy_timeout` is 5 seconds, and foreign keys are enabled.
- A dry-run that finds no database file does not create one.

#### An older tree can be moved forward

- `migrate` moves `{fanclub_id}_{name}/{post_id}_{title}/` into the id-only layout and refreshes the viewer.
- `--hash` computes sha256 during the move and writes it to the database. `--dry-run` neither moves files nor updates the viewer.

#### The same invocation is meant to be repeated

- A fanclub URL walks that club's posts. A post URL saves that one post. Several URLs can be passed in one command. The legacy forms `fanclub {id}` and `post {id}` still parse.
- `-l` / `--limit` caps how many posts are taken, newest first. `--max-pages` caps how many list pages are read. The two limits are independent.
- Output directory, cookie path, interval, concurrency, and the other repeat settings live in TOML. A CLI flag for the same key wins. `--init-config` does not overwrite an existing file.
- A relative path inside the config file is resolved from the config file's directory. A relative `--cookies-file` is resolved from the working directory where the command runs.
- Exit status separates the outcomes. `0` is success, including a verify run with no mismatch. `1` is a download, verify, migrate, lock, or I/O failure. `2` is authentication or CSRF. `3` means the response shape was not the one this version expects, which can mean the site changed. `130` is an interrupt.
- Unknown config keys are ignored. A value of the wrong type fails at startup.
- The runtime is Python 3.12 or newer, installed with [uv](https://github.com/astral-sh/uv). Pillow is a normal dependency. Browser cookie reading is the only optional extra.

### Contents

- [Requirements and install](#requirements-and-install)
- [First run](#first-run)
- [Day-to-day use](#day-to-day-use)
- [Output and the viewer](#output-and-the-viewer)
- [Resume, verify, and migrate](#resume-verify-and-migrate)
- [Configuration file](#configuration-file)
- [Reference](#reference)
- [How it works](#how-it-works)
- [Notes](#notes)

### Requirements and install

- Python 3.12 or newer
- [uv](https://github.com/astral-sh/uv)
- A Fantia login cookie, `_session_id`

Pillow (thumbnails) is a normal dependency. Reading cookies from a browser is the only step that needs an extra component.

```bash
uv sync
uv sync --extra browser
```

### First run

`_session_id` is equivalent to full access to the account. Keep the value itself out of shell history and out of chat. Day-to-day use should be a file, or a read from the browser.

Windows Chrome and Edge often cannot be read directly, because of App-Bound encryption. Use Firefox, or a `cookies.txt` you exported yourself.

#### Read Firefox and save the cookie

Run this while the target Firefox profile is logged in to [Fantia](https://fantia.jp).

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --cookies-from-browser firefox --save-cookies
```

After the login check succeeds, `_session_id` is written as a one-line file. The destination is `FANTIA_COOKIES_FILE`, then `cookies_file` in the config, then the default below. An existing file is overwritten. The value is not logged. Permissions are restricted to the current user.

- Windows: `%APPDATA%\fantia-downloader\cookies.txt`
- Elsewhere: `~/.config/fantia-downloader/cookies.txt`

The next run can omit the cookie argument.

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345
```

`--save-cookies` cannot be combined with `--verify`.

#### Place cookies.txt yourself

1. Log in to Fantia in a browser.
2. Save `_session_id` in either of these forms:
   - A Netscape `cookies.txt` that exports fantia.jp only
   - A text file with the value alone on one line
3. Put that file at the default path above. To use another location, set `cookies_file` in the config to that path.

After the file is in place, the run does not need a cookie argument.

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345
```

`--cookies-file` selects a different file for that invocation only. A relative path is resolved from the directory where the command runs, which is separate from the config file's directory. Writing `cookies.txt` alone looks in the current directory and does not look at `%APPDATA%\fantia-downloader\cookies.txt`. The flag with no path fails for a missing argument. When the config file's path should be used, omit the flag.

To point at the default location for one run, pass an absolute path.

```powershell
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --cookies-file "$env:APPDATA\fantia-downloader\cookies.txt"
```

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --cookies-file ~/.config/fantia-downloader/cookies.txt
```

One line can also be passed on standard input. The value lands in shell history, so this is a poor fit for daily use.

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --cookies-file -
```

On Windows, restrict the file ACL so other users cannot read it.

Supported browsers are `chrome`, `chromium`, `edge`, `brave`, `firefox`, `opera`, `opera-gx`, `vivaldi`, `librewolf`, and `arc`. A profile can be set only for Chromium-family browsers, as `chrome:Profile 1`. `/` and `..` are rejected. Firefox can often be read while it is running.

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --cookies-from-browser firefox
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --cookies-from-browser "chrome:Profile 1"
```

Those two forms do not write the cookie to a file. Add `--save-cookies` to keep it.

Resolution order, environment variables, and the deprecated `-c` / `--cookie` are collected under [Authentication](#authentication).

### Day-to-day use

Pass the URL as-is. A fanclub URL walks that club's post list. A post URL saves that one post. A fanclub URL with `/posts` is the same list. When the config already has `cookies_file` and `output`, the command needs neither a cookie nor an output path.

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345
uv run fantia-downloader https://fantia.jp/posts/67890
uv run fantia-downloader https://fantia.jp/fanclubs/12345/posts
```

Several URLs are separated by spaces.

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 https://fantia.jp/posts/67890
```

Cap how many posts are taken, newest first. How many list pages are read is a separate cap. `--max-pages 1` reads the first page only.

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 -l 10
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --max-pages 1
```

Skip saving, and log only how many files would be new and how many are already present.

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --dry-run
uv run fantia-downloader https://fantia.jp/posts/67890 --dry-run
```

Override the output directory, the interval, and concurrency for this run. When the same key exists in the config, the command value wins.

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 -o D:/fantia --interval 1 --concurrency 1
```

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --include-thumb
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --deep-check
uv run fantia-downloader https://fantia.jp/fanclubs/12345 -v
```

`--include-thumb` also saves post thumbnails. `--deep-check` confirms existing files with HEAD. `-v` prints request detail.

Put media on a share and keep only the SQLite index on a local disk.

```powershell
uv run fantia-downloader https://fantia.jp/fanclubs/12345 -o //192.168.1.10/share/fantia --database D:/fantia/fantia-archive.sqlite
```

The legacy forms `fanclub 12345` and `post 67890` are still accepted. New invocations should use URLs.

Two processes cannot update the same output directory. The second one exits with a lock error.

### Output and the viewer

The default output directory is `downloads`. Change it with `output` in the config or with `-o`.

```text
downloads/
  fantia-archive.sqlite
  fanclub_12345/
    index.html
    texts.json
    viewer/
      post_67890.js
      thumbs/67890/100_1.jpg
      vendor/
    post_67890/
      metadata.json
      100_1.jpg
      200_3.mp4
```

Open `index.html` in a browser. No server is required. Fanclub name, post time, body, images, and video can all be read from that folder. A list of thousands of posts draws only the rows on screen. Dates are shown in Japan time, as in `2025年7月30日(水)`. An API string such as `Mon, 01 Jan 2024 00:00:00 +0900` is rewritten into the same form.

`texts.json` sits beside `index.html`. It collects each post title and, per content block, the title and body, in the same order as the list. The body stays as it is in `metadata.json`, including `[image:…]`. Previous post titles remain in `title_history`. Previous content remains in `revisions` in the same file. Empty titles and whitespace-only bodies are omitted. A title of `post-body` is omitted too. Expired, locked, unknown, and retained content is kept even without a body, and carries `kind`. Items present only in `skipped_contents` are added in the same order. An id already present in `contents` is not repeated. The body copied into `index.html` for search is the full text with image markers removed and whitespace collapsed. Previous titles and previous bodies are included in search. The body shown on screen is the full text in `viewer/post_{id}.js`. Previous values are folded under "previous title" and "previous body".

The list is newest first, with a heading per month. The same timestamp is ordered by descending post id. A post whose date cannot be parsed goes in the trailing "no date" group. The post id is shown beside the title in the list and beside the body heading. The id on the body side opens `https://fantia.jp/posts/{id}` in a new tab. Search matches the post id too.

The post-lead body is placed at the start of each post. Its internal id `post-body` is hidden. Every other content block shows its content id beside the heading. Ids for locked and similar states are attached to the count under the body. A post with no cover image shows an image placeholder in the left-hand list.

Main viewer actions:

| Action | Result |
| --- | --- |
| Search box | Filters by post id, title, tags, and the full body |
| Year and month | Jumps to the first post of that month |
| Focus the list, then J / K or ↑ / ↓ | Opens the previous or next post |
| Click an image | Opens the original file in Viewer.js. The wheel zooms. The overlay shows file name, byte size, and pixel size. ← / → move. Esc or a backdrop click closes it |
| Video thumbnail | Plays that video alone in Plyr. The frame matches the video's aspect ratio. While the player is focused, space toggles play and pause |
| Address `#post_67890` | Reloads with that post open |

Videos line up as thumbnails, the same way images do. A click plays that one file in Plyr. `.mp4`, `.m4v`, and `.webm` play. `.mov` is attempted, and a failure offers "open file". `.mkv`, `.avi`, `.wmv`, `.mpeg`, and `.mpg` state up front that playback is unavailable and can be opened in the associated application. A thumbnail is created only when `ffmpeg` is available. Otherwise a placeholder is shown. Viewer.js and Plyr ship in `viewer/vendor/`. The page does not fetch them from outside.

A post whose known body and known files are all on disk is marked `complete`. `locked` and `local_only` after access was lost, and retained body text, still count when the bytes are present. A post that has a block only in `skipped_contents`, with neither file nor text, does not get the mark. A post whose listed file is missing from disk does not get it either. In the list the mark sits beside the date. In the body it sits beside the date and the media count. It is not shown per content block.

Tags and the like count are `tags` and `likes_count` from the post API. The like count is shown as a chip such as `★4` beside the date in the list and in the body. Tags are laid out above the body, and clicking one filters to that tag. Posts whose `metadata.json` does not have the fields yet omit them.

Images in the list, the grid, and the body are JPEG thumbnails with a 480-pixel long edge. The original file is shown only when enlarged. A post without `metadata.json` is omitted from the list. An output tree saved with `--no-metadata` cannot build a viewer. `--dry-run` does not write `index.html` or `texts.json`.

Copying the fanclub folder moves the viewer with it. Deleting `viewer/` is repaired by the next download or by `migrate`.

### Resume, verify, and migrate

Running the same URL again reads the SQLite index and the files on disk, and fetches only the difference. The checks are file existence, size, and `source_url` with the query string removed. A title change does not change the path. Deleting a file by hand makes the next run fetch it again.

Remote metadata for an existing file (ETag or size) is read with HEAD only when `--deep-check` is set.

```bash
uv run fantia-downloader --verify -o downloads
uv run fantia-downloader --verify https://fantia.jp/fanclubs/12345
uv run fantia-downloader --verify https://fantia.jp/posts/67890
uv run fantia-downloader --verify -o downloads -l 100
```

`--verify` does not download. For files the database marks as fetched, it re-reads size and sha256. A mismatch becomes `corrupt` and is fetched again on the next normal run. A missing sha256 is computed and stored on the spot. Passing a URL limits verification to that fanclub or that post. `-l` caps how many files are verified. The cookie is unused.

When the output tree still has the old `{fanclub_id}_{name}/{post_id}_{title}/` layout, migrate first.

```bash
uv run fantia-downloader migrate -o downloads --dry-run
uv run fantia-downloader migrate -o downloads
uv run fantia-downloader migrate -o downloads --hash
```

`--hash` computes sha256 while moving and writes it to the database. The viewer is updated for the stable layout after the move. `--dry-run` neither moves files nor updates the viewer.

### Configuration file

Repeated output and cookie paths belong in TOML. The `_session_id` value itself is not written there. Only the file path is.

- Windows: `%APPDATA%\fantia-downloader\config.toml`
- Elsewhere: `~/.config/fantia-downloader/config.toml`

```bash
uv run fantia-downloader --init-config
```

An existing file is left in place. To create a sample at another path, use `--config PATH --init-config`.

```toml
cookies_file = "cookies.txt"
output = "downloads"
concurrency = 2
interval = 0.5
max_pages = 500
include_thumb = false
save_metadata = true
```

A relative path is resolved from the directory that contains `config.toml`. `cookies_file = "cookies.txt"` means the `cookies.txt` beside the config file. That is a different place from a command-line `--cookies-file cookies.txt`. When the same key is also set on the CLI, the CLI wins. The key list is under [Configuration keys](#configuration-keys).

After the config exists, a URL is enough. Add `-o` to change the output directory for one run. Put `--config` near the front when using another config file.

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345
uv run fantia-downloader https://fantia.jp/fanclubs/12345 -o D:/other
uv run fantia-downloader --config D:/fantia/config.toml https://fantia.jp/fanclubs/12345
uv run fantia-downloader --version
```

In TOML on Windows, `\f` and `\n` inside double quotes become control characters. Write a UNC path as `//192.168.1.10/share/fantia`. To keep backslashes, use single quotes: `'\\192.168.1.10\share\fantia'`.

To put media on a NAS and keep only the database local, set `database` to a local path. To put the database on the NAS as well, set `sqlite_journal_mode = "delete"`. WAL and SMB are a poor match.

### Reference

#### Commands

```text
fantia-downloader [options] [TARGET ...]
fantia-downloader migrate [options]
fantia-downloader --init-config
fantia-downloader --version
```

`TARGET` is one of the following.

| Form | Meaning |
| --- | --- |
| `https://fantia.jp/fanclubs/{id}` | Save that fanclub's posts in order |
| `https://fantia.jp/fanclubs/{id}/posts` | Same as above |
| `https://fantia.jp/posts/{id}` | Save one post |
| `fanclub {id}` | Compatibility form. A fanclub |
| `post {id}` | Compatibility form. One post |

A normal download requires `TARGET`. `--init-config`, `migrate`, and `--verify` can run with no URL. A URL passed to `--verify` limits verification to that fanclub or that post.

#### Download options

An omitted option uses the config file, then the default in parentheses.

| Option | Default | Description |
| --- | --- | --- |
| `--config PATH` | Per-OS `config.toml` | Config file |
| `--init-config` | | Write a sample config and exit. An existing file is left in place |
| `--cookies-file PATH` | Resolved as in [Authentication](#authentication) | Netscape format, or one line containing `_session_id`. A relative path is resolved from the working directory. `-` reads standard input. Omit the flag to use `cookies_file` from the config. Cannot be combined with `--cookies-from-browser` |
| `--cookies-from-browser BROWSER[:PROFILE]` | | Read `_session_id` from a logged-in browser. Requires `uv sync --extra browser` |
| `--save-cookies` | | After the login check, write the cookie to a file. Cannot be combined with `--verify` |
| `-c` / `--cookie` | | Deprecated. Pass the value directly. Hidden from help |
| `-o` / `--output PATH` | `downloads` | Output directory |
| `--database PATH` | `{output}/fantia-archive.sqlite` | SQLite index |
| `--concurrency N` | `2` | Parallel media downloads. 1 or more |
| `--interval SEC` | `0.5` | Gap before a request, in seconds. 0 or more |
| `--max-pages N` | `500` | Page cap for a fanclub list |
| `-l` / `--limit N` | Unlimited | Posts per fanclub. With `--verify`, files to verify |
| `--dry-run` | | Print the plan only. The database is read-only. The viewer is not written |
| `--verify` | | Re-read size and sha256 of fetched files. Does not download |
| `--deep-check` | Off | Also confirm remote metadata of existing files with HEAD |
| `--include-thumb` | Off | Also save post thumbnails |
| `--no-metadata` | | Do not write `metadata.json`. The viewer then has no source material |
| `-v` / `--verbose` | | Debug log |
| `--version` | | Print the version and exit |

#### migrate options

| Option | Description |
| --- | --- |
| `--config PATH` | Config file |
| `-o` / `--output PATH` | Output directory to migrate. Default is the config value or `downloads` |
| `--database PATH` | SQLite index. Default is the config value or `{output}/fantia-archive.sqlite` |
| `--dry-run` | Print the plan and do not move files |
| `--hash` | Compute sha256 during the move and write it to the database |
| `-v` / `--verbose` | Debug log |

#### Exit status

| Code | Meaning |
| --- | --- |
| `0` | Finished. Includes `--verify` with no mismatch |
| `1` | Download failure, verify mismatch, migrate error, lock failure, or I/O error |
| `2` | Authentication or CSRF failure. The cookie may have expired |
| `3` | The response shape was not the one this version expects. The site may have changed |
| `130` | Interrupted (Ctrl+C). Viewers for fanclubs saved before the interrupt are still updated |

A failed post does not stop the fanclub walk. Permanent errors and errors that remain after retries are counted in the completion log, and the exit status is `1`. An authentication error or a structure error stops the whole run there.

#### Authentication

`_session_id` is chosen in this order. A higher entry wins.

1. `--cookies-from-browser` or `--cookies-file` (setting both is an error)
2. Environment variable `FANTIA_COOKIES_FILE`
3. `cookies_file` in the config
4. The default `cookies.txt`
5. Environment variable `FANTIA_SESSION_ID`
6. `-c` / `--cookie`

```bash
# bash
export FANTIA_COOKIES_FILE=~/.config/fantia-downloader/cookies.txt

# PowerShell
$env:FANTIA_COOKIES_FILE = "$env:APPDATA\fantia-downloader\cookies.txt"
```

`FANTIA_SESSION_ID` is easy to leak into child processes and CI logs. Daily use should be a file. Keep the cookie file out of git, shared folders, and public cloud paths. When it expires, log in again in the browser and refresh the file the same way.

A run with neither a file flag nor a browser flag uses step 2 and below. That is the normal path when the config has `cookies_file`.

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345
```

Read the browser for this run only. This form does not save a file.

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --cookies-from-browser firefox
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --cookies-from-browser "chrome:Profile 1" --save-cookies
```

`--save-cookies` writes to `FANTIA_COOKIES_FILE`, then `cookies_file` in the config, then the default path.

#### Configuration keys

| Key | Type | Default | Description |
| --- | --- | --- | --- |
| `cookies_file` | string | | Cookie file. A relative path is resolved from the config file's directory |
| `output` | string | `downloads` (on the CLI) | Output directory. Write UNC as `//server/share/path` |
| `database` | string | `{output}/fantia-archive.sqlite` | SQLite path. A local path is the better fit for a NAS layout |
| `sqlite_journal_mode` | `wal` or `delete` | `wal` | Use `delete` when the database sits on SMB |
| `concurrency` | integer ≥ 1 | `2` | Parallel media downloads |
| `interval` | number ≥ 0 | `0.5` | Gap before a request, in seconds |
| `max_pages` | integer ≥ 1 | `500` | List page cap |
| `include_thumb` | boolean | `false` | Also save post thumbnails |
| `save_metadata` | boolean | `true` | Write `metadata.json` |
| `hash_max_bytes` | integer ≥ 1 | Unlimited | Skip sha256 at download time for files larger than this |

Keys absent from the table are ignored. A value of the wrong type fails at startup.

#### Directories

```text
{output}/
  fantia-archive.sqlite
  fanclub_{fanclub_id}/
    index.html
    texts.json
    viewer/post_{post_id}.js
    viewer/thumbs/{post_id}/{stem}.jpg
    viewer/vendor/
    post_{post_id}/
      metadata.json
      {content_id}_{file_id}[_{name}].{ext}
```

Ids are digits only. Display names and titles can change without changing directory names. `viewer/` is not a post directory. `migrate` does not register it as media. Windows `Thumbs.db` and `ehthumbs.db` are also left out of the media set and out of the viewer.

What is saved:

| Kind | What is stored |
| --- | --- |
| Photo gallery | Each image. The gallery-wide ZIP `download_uri` is outside the save set |
| Blog | Body, and images in the body. Image positions are `[image:{file_id}]` |
| Post lead | Body whose `content_id` is `post-body`. Placed first in `contents`. The viewer hides this id |
| File attachment | Images, video, and other files. A `file` category item is saved even with no extension |
| Thumbnail | Only with `--include-thumb` or `include_thumb = true` |

A blog `comment` flattens Quill Delta to plain text. Any other `comment` is kept as `text` unchanged. An empty body omits the key itself.

#### metadata.json

One file per post directory. It feeds both the viewer and the map that remains after access is lost.

```json
{
  "post_id": "67890",
  "title": "タイトル",
  "posted_at": "2024-03-12T12:00:00.000+09:00",
  "fanclub_id": "12345",
  "fanclub_name": "ファンクラブ名",
  "tags": ["夏", "海"],
  "likes_count": 12,
  "skipped_contents": [
    {"content_id": "300", "status": "plan_only", "kind": "locked"}
  ],
  "contents": [
    {
      "content_id": "post-body",
      "category": "blog",
      "title": "",
      "visible_status": "visible",
      "kind": "visible",
      "text": "本文\n[image:9]\n続き",
      "text_source": "current",
      "files": []
    },
    {
      "content_id": "100",
      "category": "photo_gallery",
      "title": "",
      "visible_status": "visible",
      "kind": "visible",
      "files": [
        {
          "file_id": "1",
          "url": "https://example.example/100_1.jpg",
          "local_filename": "100_1.jpg",
          "relative_path": "fanclub_12345/post_67890/100_1.jpg",
          "availability": "current"
        }
      ]
    }
  ],
  "raw_keys": ["id", "title"]
}
```

`url` is a reference with the query string removed. Signed tokens are not kept.

`tags` stores tag names only, in API order, with duplicates removed. `likes_count` is the like count at fetch time, which is the favorite count shown on screen. When the response has no integer, the value is `null`. Both fields are overwritten on every run.

`title_history` holds previous post titles after the title changes. `contents[].revisions` holds previous titles or bodies after that content changes. Both append oldest first. `recorded_at` on each entry is the time the difference was detected and written, which is separate from the time the author edited the post. Fetching the same value again does not append. An empty previous value is omitted. A trailing snapshot identical to the latest value is removed.

`files[].availability`

| Value | Meaning |
| --- | --- |
| `current` | Present in this response and in the save set |
| `local_only` | Absent from this response, but a previous fetch is `ok` in the database and the file is on disk |

Running again after leaving a plan does not drop the map of files already on disk. Body text from this response overwrites with `text_source: current`. When the response has no body, the previous `metadata.json` is carried forward as `text_source: retained`. `revisions` are kept in that case. Content that disappeared from the API while a file or a body remains is `kind: retained`.

`contents[].kind` is one of `visible`, `locked`, `expired`, `unknown`, and `retained`.

#### skipped_contents

This is the permission log for `post_contents` that are not `visible` this time and that left neither a file nor a body in `contents`. Nothing is downloaded. Files and body text that remain locally live only in `contents`, and the same id is not written here. This array is separate from the count of existing files skipped by the diff ( `skipped_existing` in the completion log).

| Field | Meaning |
| --- | --- |
| `content_id` | Content id |
| `status` | API `visible_status`. `(empty)` when blank |
| `kind` | Class from the table below |
| `title` | API title. Omitted when empty |

| kind | Meaning | Example status |
| --- | --- | --- |
| `locked` | A known permission or unpublished state | `uncatchable`, `catchable`, `invisible`, `locked`, `members_only`, `plan_only` |
| `expired` | The viewing window has passed | `expired` |
| `unknown` | Unsupported, or the status was missing | A new status, or an empty string |

`catchable` is aimed at a higher plan, and the response includes no file URL. It is counted as the same permission gap as `uncatchable`.

`skipped_contents` is rewritten each run from the current permission state. Locked or expired content with neither a file nor a body remains only here. Expired content that has a title is shown in the viewer body with the content id and the title. The files inside it are not shown. The count under the body includes only ids that are absent from `contents`. An id already in `contents` is not added to the count, including from an older `metadata.json`. The completion-log lines for permission skips, expiry skips, and `unknown_visibility` count API responses, which is separate from the length of this array. `expired` is a known state, so it is left out of the site-change warning. A rise in `unknown` is a reason to suspect a site-side change.

#### Index database

`fantia-archive.sqlite` is the index used for diff decisions. Media status values:

| status | Meaning |
| --- | --- |
| `ok` | Fetched. Holds a size and, when computed, a sha256 |
| `failed` | The fetch failed |
| `partial` | Only part of the file was written |
| `missing` | `--verify` found no file on disk |
| `corrupt` | `--verify` found a size or sha256 mismatch |

`corrupt` and `missing` are fetched again on the next normal run. A file whose sha256 was omitted because it exceeded `hash_max_bytes` is hashed and filled in during `--verify`.

Two processes cannot update the same `output` at once. Failure to take the lock exits with status `1`.

### How it works

A public bulk fanclub API was not found. The tool combines post-list HTML with the site's internal web API.

1. Resolve `_session_id` in the order under [Authentication](#authentication).
2. Take a CSRF token from the top page, and confirm the login with `/api/v1/me`.
3. Collect post ids from the HTML of `/fanclubs/{id}/posts?page=N`. Stop on an empty page, a repeated id, or `--max-pages`.
4. Read `post_contents` from `/api/v1/posts/{id}`. The CSRF token is reused, and a 403 refreshes it for one retry.
5. Save under the stable-id path, and record path, size, and sha256 in SQLite.
6. Write `metadata.json`, and at the end rebuild that fanclub's `index.html` and `texts.json`.

An interrupt still updates viewers for fanclubs saved up to that point.

### Notes

- This is an unofficial automation tool. Fantia's terms may not allow it. Use it at your own risk, after understanding risks such as account limits.
- It depends on a private internal web API. A site change can stop it from working.
- It can save only content that account is allowed to see.
- Follow the terms and copyright law. Do not redistribute downloaded files.
- Do not push the interval or the concurrency to an extreme. The defaults are a 0.5-second gap and 2 parallel downloads.

## 日本語

### 紹介

fantia-downloader は、ログイン中のアカウントがすでに読める Fantia のファンクラブ投稿を手元へ残す Python のコマンドラインツールである。1回の実行で、ギャラリー画像、ブログ本文、動画を含む添付ファイルを保存し、そのファンクラブ用の HTML ビューワーを組み立てる。`index.html` を開くのにサーバーは要らない。

このツールが呼べる公開の一括書き出し API は無い。クローラは、投稿一覧の HTML と、サイトがブラウザで使っているのと同じ Web 内部 API を、そのアカウントの Cookie `_session_id` で読む。保存できるのは、そのアカウントが開ける投稿だけである。

本体は CLI である。ファンクラブのアーカイブはファイル数の多い長い実行であり、再開、差分スキップ、リクエスト間隔の制御を、保存先の索引と並べて扱える。2回目以降は、新しい投稿と、欠けているか索引と一致しなくなったファイルだけを取りにいく。

ディレクトリ名は数字の ID だけである。投稿やファンクラブの名前が変わっても、ファイルの場所は動かない。読むために必要なものはファンクラブのフォルダに揃う。本文、画像、動画は `index.html` から開ける。SQLite の索引はメディアと分けて置ける。ファイル本体を NAS に置き、データベースだけをローカルディスクに残す運用ができる。

実装の対象は Python 3.12 以上である。HTTP は [httpx](https://www.python-httpx.org/)、画像サムネイルは Pillow、ブラウザからの Cookie 読み取りは [rookiepy](https://github.com/thewh1teagle/rookie) を使った任意追加である。アーカイブ索引は標準ライブラリの SQLite である。

非公式のツールである。利用規約、著作権、リクエスト間隔については末尾の注意にまとめてある。

### 特徴

#### 投稿の各部分を、あとから読める形で残す

- フォトギャラリーは画像を1枚ずつ保存する。ギャラリー全体の ZIP 用 `download_uri` は保存対象の外である。
- ブログは本文と、本文中の画像を残す。Quill Delta の `comment` はプレーンテキストへ畳み、画像の位置は `[image:{file_id}]` として本文に残す。
- 投稿リードはコンテンツ ID `post-body` として保存し、先頭に置く。ビューワーはこの内部 ID を画面に出さない。
- ファイル添付は画像、動画、その他のファイルを含む。拡張子の無い `file` カテゴリも保存する。
- 投稿サムネイルは `--include-thumb` または `include_thumb = true` のときだけ保存する。

#### 2回目は差分だけを取りにいく

- 正とするのはディスク上のファイルと SQLite の行である。スキップ判定は、ファイルの存在、サイズ、クエリを除いた `source_url` である。
- タイトルが変わってもディレクトリ名は変わらない。ファイルを手で消すと、次回そのファイルを取り直す。
- `--deep-check` を付けたとき、ETag、Last-Modified、Content-Length を HEAD で比べ、リモート側のメタデータが変わっていれば取り直す。
- 再取得では、状態が `ok` で実ファイルも一致する行について、保存済みの ETag と Last-Modified を送る。304 が返ったら、手元のバイト列はそのまま残す。
- メディアは `.part` へストリーミングし、`fsync` してから本ファイルへ置き換える。ボディはメモリに載せない。空の応答と Content-Length の不一致は拒否し、失敗した試行は `.part` を消す。
- sha256 は書き込みながら計算する。`hash_max_bytes` を超えるファイルは、取得時のハッシュを省略できる。
- ディスク不足のような致命的な I/O は、待ちのダウンロードを取り消して全体を止める。個別の投稿失敗と、再試行後に残った失敗は件数に残し、ファンクラブの巡回は続ける。認証エラーと応答構造のエラーは、そこで全体を止める。
- Ctrl+C でも、そこまでに保存できたファンクラブのビューワーは更新する。
- 1つの保存先は1プロセスが持つ。ロックは非ブロッキングで、Windows は `msvcrt`、それ以外は `fcntl` である。2本目は索引を書く前に終了する。
- メディアの同時ダウンロード数の既定は 2、リクエスト開始前の間隔の既定は 0.5 秒である。間隔のロックは開始だけを抑え、ボディの読み取りは次の開始を止めない。
- HTTP 429 は `Retry-After` に従い、その期限まで後続のリクエストも待つ。HTTP 5xx と通信エラーは、上限 30 秒の指数バックオフで最大 3 回試す。
- 通常のリクエストのタイムアウトは 60 秒である。メディアのダウンロードは 600 秒である。
- CSRF トークンは使い回す。API が 403 を返したときだけトークンを取り直し、その呼び出しを1回再試行する。
- 一覧ページは HTML から投稿 ID を集める。空ページ、既出の ID、または `--max-pages` で一覧を終えるので、同じ ID の繰り返しで進み続けない。本文とファイル URL は投稿 API から取る。巡回中の投稿が、対象ファンクラブと違う `fanclub_id` を返したら、そこで止める。

#### 取り終えたファイルは、あとから照合できる

- `--verify` はダウンロードしない。保存済みの行について、サイズと sha256 を読み直す。不一致は `corrupt`、実ファイルが無いものは `missing` になり、次回の通常実行で取り直す。sha256 が無い行は、その場で計算して保存する。
- URL を渡すと、そのファンクラブまたはその投稿だけを検証する。検証に Cookie は使わない。
- `--dry-run` は計画だけを出す。データベースは読み取り専用で、ビューワーは書かない。データベースファイルがまだ無いときは、プロセス内のメモリ DB で見積もる。
- 索引は保存先の絶対パスを覚え、別のディレクトリに紐づいたデータベースは開かない。このビルドが期待する版と違うスキーマも、起動時に失敗する。

#### 権限を失ったあとや、あとからの編集でも、手元の対応表は残る

- プランをやめたあとも、ディスク上にあるファイルは `metadata.json` に `local_only` として残る。
- 今回の応答に本文があるときは `text_source: current` で保存する。応答に本文が無くなったときは、直前の `metadata.json` から `text_source: retained` として引き継ぐ。
- 変更前の投稿タイトルは `title_history` へ足す。変更前のコンテンツのタイトルまたは本文は `contents[].revisions` へ、古い順に足す。空の変更前は残さない。同じ値の再取得ではエントリを増やさない。`recorded_at` は、このツールが差を検知した時刻であり、投稿者が編集した時刻とは別である。
- 今回は見えず、ファイルも本文も残らなかったコンテンツは `skipped_contents` に記録する。これらはダウンロードしない。`locked` と `expired` は既知の状態である。`unknown` が増えることは、サイト側のステータス値が変わった可能性を示す材料になる。
- ディスクとログに書く URL はクエリを除く。署名付きトークンは残さない。

#### ファンクラブのフォルダが、そのままビューワーである

- `index.html` をブラウザで開く。サーバーは要らない。Viewer.js と Plyr は `viewer/vendor/` に同梱し、ページはそれらをネットワークから取らない。
- 投稿が数千件でも、一覧は画面内の行だけを描画する。
- 検索は投稿 ID、タイトル、タグ、本文全体に当たる。変更前のタイトルと変更前の本文も含む。検索文字列は画像マーカーを除き、空白を畳む。画面に出す本文は `viewer/post_{id}.js` の全文で、変更前は「以前のタイトル」「以前の本文」として畳む。
- 一覧は新しい順で、月ごとに見出しを付ける。同じ日時は投稿 ID の大きい順である。日付を読めない投稿は末尾の「日付なし」に置く。日付は日本時間で、`2025年7月30日(水)` のように出す。API が `Mon, 01 Jan 2024 00:00:00 +0900` のような文字列でも、同じ形に直す。
- 画像をクリックすると、元ファイルを Viewer.js で開く。ホイールで拡大縮小でき、ファイル名、バイトサイズ、ピクセル数を出す。左右で画像を移動する。Esc か背景クリックで閉じる。
- 動画は画像と同じサムネイルの並びに置く。クリックすると、その1本だけを Plyr で再生し、枠は動画の縦横比に合わせる。プレイヤーにフォーカスがあるとき、スペースで再生と一時停止を切り替える。`.mp4`、`.m4v`、`.webm` は再生する。`.mov` は再生を試み、失敗したら「ファイルを開く」を出す。`.mkv`、`.avi`、`.wmv`、`.mpeg`、`.mpg` は、ページ内では再生できない旨を最初から出し、関連付けられたアプリで開く。動画サムネイルは `ffmpeg` が `PATH` にあるときだけ作る。無いときはプレースホルダを出す。
- 一覧、グリッド、本文中の画像は、長辺 480px の JPEG サムネイルである。元ファイルを出すのは拡大したときだけである。
- 知っている本文と知っているファイルが揃っている投稿には `complete` を付ける。権限を失ったあとの `locked` と `local_only`、引き継いだ本文も、バイト列または本文が実際にあれば揃っている側に数える。`skipped_contents` にだけあり、ファイルも本文も無いブロックがある投稿は付けない。一覧にあるファイルがディスクに無い投稿も付けない。印は投稿単位で、一覧では日付の横、本文では日付とメディア数の横に出す。
- タグは本文の上に並べ、押すとそのタグで絞り込む。`likes_count` のお気に入り数は `★4` のような枠で出す。`metadata.json` にこれらのフィールドが無い投稿では出さない。
- アドレスの `#post_67890` で、その投稿を開いた状態に戻れる。本文側の投稿 ID は `https://fantia.jp/posts/{id}` を別タブで開く。検索は投稿 ID にも当たる。
- `texts.json` は `index.html` と同じ階層に置き、ビューワーと同じ順で、タイトルと、コンテンツごとのタイトルおよび本文を書く。変更前のタイトルは `title_history`、変更前のコンテンツは `revisions` に残す。空のタイトルと、空白だけの本文は書かない。タイトルが `post-body` のときも書かない。期限切れ、権限不足、不明、引き継ぎのコンテンツは、本文が無くても残し、`kind` を付ける。`skipped_contents` にだけあるものは、同じ並びに足す。すでに `contents` にある ID は重ねない。
- 変わっていない投稿は、既存の投稿スクリプトとサムネイルを再利用するので、再構築でその分をやり直さない。`index.html`、`texts.json`、投稿スクリプトは一時ファイルへ書き、`fsync` してから置き換える。使われなくなったサムネイルと投稿スクリプトは削除する。
- ファンクラブフォルダをコピーすれば、ビューワーも一緒に移動する。`viewer/` を消しても、次回のダウンロードか `migrate` で作り直す。
- `metadata.json` の無い投稿は一覧から外す。`--no-metadata` の保存先では、ビューワーの材料が無い。`--dry-run` は `index.html` と `texts.json` を書かない。`viewer/` は投稿ディレクトリではなく、`migrate` はここをメディアとして登録しない。Windows の `Thumbs.db` と `ehthumbs.db` も同様に無視する。

#### 通信とパスは、狭い範囲に限る

- メディア URL は HTTPS であり、ホストは `fantia.jp` かそのサブドメインである。ループバック、プライベート、リンクローカル、マルチキャスト、予約済み、未指定のアドレスは拒否する。
- リダイレクト先は、次の接続の前に検証する。連鎖は 5 回で止める。
- HTML または JSON の `Content-Type` はメディアとして書かない。型が無いか `application/octet-stream` のときは先頭チャンクを調べ、HTML らしき応答と JSON らしき応答を拒否する。
- サインイン画面へのリダイレクトは認証失敗である。
- 出力パスは保存先の配下に限る。シンボリックリンクは拒否する。
- ファイル名はサニタイズする。長すぎる名前は ID とハッシュへ短縮する。メディアキーまたは出力パスの衝突は構造エラーとして、実行を止める。
- `_session_id` の値はログに出さない。Cookie ファイルは、現在のユーザーだけが読み書きできる権限で書く。保存先がシンボリックリンクなら拒否する。カレントディレクトリ配下へ保存するときは警告する。コミットや共有をしやすい場所だからである。
- ブラウザから Cookie を読む機能は任意であり、`uv sync --extra browser` が要る。`/` や `..` を含むプロファイル名は拒否する。
- Cookie の解決順は、CLI の指定、`FANTIA_COOKIES_FILE`、設定の `cookies_file`、既定の `cookies.txt`、`FANTIA_SESSION_ID`、非推奨の `-c` / `--cookie` である。
- リクエストには、このツールの名前を入れた User-Agent を付ける。

#### 索引はメディアと分けて置ける

- メディアを共有フォルダに置き、SQLite ファイルだけをローカルディスクに残せる。
- ジャーナルの既定は WAL で、`synchronous=NORMAL` である。データベースを SMB 上に置くときは `sqlite_journal_mode = "delete"` にし、このとき `synchronous=FULL` になる。WAL と SMB の相性は悪い。
- `busy_timeout` は 5 秒で、外部キー制約は有効である。
- データベースファイルが無い状態の dry-run は、ファイルを新規作成しない。

#### 古いディレクトリ構成は、先へ移せる

- `migrate` は `{fanclub_id}_{名前}/{post_id}_{タイトル}/` を、ID だけのレイアウトへ移し、ビューワーを更新する。
- `--hash` は移動しながら sha256 を計算し、データベースへ書く。`--dry-run` は移動もビューワーの更新もしない。

#### 同じ呼び出しを、繰り返して使う

- ファンクラブ URL はそのファンクラブの投稿をたどる。投稿 URL はその1件を保存する。複数の URL を1つのコマンドに渡せる。互換形式の `fanclub {id}` と `post {id}` も解釈する。
- `-l` / `--limit` は、新しい方から取る投稿数の上限である。`--max-pages` は読む一覧ページ数の上限である。この2つは別の上限である。
- 保存先、Cookie のパス、間隔、同時接続、そのほか繰り返す設定は TOML に書く。同じキーを CLI で指定したときは CLI が優先する。`--init-config` は既存ファイルを上書きしない。
- 設定ファイルの中の相対パスは、その設定ファイルがあるディレクトリを基準に解決する。相対パスの `--cookies-file` は、コマンドを実行した作業ディレクトリを基準に解決する。
- 終了コードで結果を分けられる。`0` は成功で、不一致の無かった verify も含む。`1` はダウンロード、検証、移行、ロック、入出力の失敗である。`2` は認証または CSRF である。`3` は、応答の形がこの版の想定と違うことを意味し、サイト側の変更であり得る。`130` は中断である。
- 未知の設定キーは無視する。型の違う値は起動時に失敗する。
- 実行環境は Python 3.12 以上で、[uv](https://github.com/astral-sh/uv) を使って入れる。Pillow は通常の依存である。任意追加が要るのは、ブラウザの Cookie 読み取りだけである。

### 目次

- [必要環境とインストール](#必要環境とインストール)
- [最初の実行](#最初の実行)
- [日常の使い方](#日常の使い方)
- [保存先とビューワー](#保存先とビューワー)
- [再開と検証と移行](#再開と検証と移行)
- [設定ファイル](#設定ファイル)
- [リファレンス](#リファレンス)
- [仕組み](#仕組み)
- [注意](#注意)

### 必要環境とインストール

- Python 3.12 以上
- [uv](https://github.com/astral-sh/uv)
- Fantia にログイン済みの Cookie `_session_id`

Pillow（サムネイル）は通常の依存に含まれる。ブラウザから Cookie を読む場合だけ追加コンポーネントが要る。

```bash
uv sync
uv sync --extra browser
```

### 最初の実行

`_session_id` はアカウントへのフルアクセスと同等である。値そのものをシェル履歴やチャットに残さない。常用はファイルか、ブラウザからの読み取りにする。

Windows の Chrome / Edge 系は App-Bound 暗号化のため、Cookie を直接読めないことが多い。Firefox、または手元で書き出した `cookies.txt` を使う。

#### Firefox から読んで保存する

対象の Firefox で [Fantia](https://fantia.jp) にログインした状態で実行する。

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --cookies-from-browser firefox --save-cookies
```

ログイン確認のあと、`_session_id` を1行のファイルへ書く。保存先は `FANTIA_COOKIES_FILE`、設定の `cookies_file`、なければ次のデフォルトである。既存ファイルは上書きする。値はログに出さない。権限は現在のユーザーだけが読み書きできるようにする。

- Windows: `%APPDATA%\fantia-downloader\cookies.txt`
- その他: `~/.config/fantia-downloader/cookies.txt`

次回からは Cookie の指定を省ける。

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345
```

`--save-cookies` は `--verify` と同時に使えない。

#### cookies.txt を自分で置く

1. ブラウザで Fantia にログインする
2. `_session_id` を次のどちらかで保存する
   - Netscape 形式の `cookies.txt`（fantia.jp だけをエクスポートする）
   - 値だけを1行書いたテキスト
3. 上のデフォルトパスに置く。別の場所に置くときは、設定の `cookies_file` にそのパスを書く

置いたあとの実行に Cookie の引数は要らない。

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345
```

`--cookies-file` は、その実行だけ別のファイルを使うときのための指定である。相対パスの基準は、コマンドを実行したディレクトリである。設定ファイルのディレクトリではない。`cookies.txt` とだけ書くとカレントディレクトリのファイルを探し、`%APPDATA%\fantia-downloader\cookies.txt` は見ない。フラグだけを書いてパスを省くと、引数不足で止まる。設定のファイルを使うときはフラグ自体を書かない。

設定置き場をこの実行だけ明示するときは、絶対パスを渡す。

```powershell
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --cookies-file "$env:APPDATA\fantia-downloader\cookies.txt"
```

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --cookies-file ~/.config/fantia-downloader/cookies.txt
```

標準入力から1行渡すこともできる。値はシェル履歴に残るので、常用にはしない。

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --cookies-file -
```

Windows では他ユーザーから読めないよう、ファイルのアクセス権を制限する。

対応ブラウザは `chrome`, `chromium`, `edge`, `brave`, `firefox`, `opera`, `opera-gx`, `vivaldi`, `librewolf`, `arc` である。プロファイルは Chromium 系のみ `chrome:Profile 1` の形で指定できる。`/` や `..` は拒否する。Firefox は起動中でも読めることが多い。

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --cookies-from-browser firefox
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --cookies-from-browser "chrome:Profile 1"
```

上の2つは Cookie をファイルへ書かない。残すときは `--save-cookies` を足す。

解決の優先順位、環境変数、非推奨の `-c/--cookie` は [認証](#認証) にまとめてある。

### 日常の使い方

URL をそのまま渡す。ファンクラブ URL はそのファンクラブの投稿一覧をたどる。投稿 URL はその1件だけを取る。`/posts` 付きのファンクラブ URL も同じ一覧である。設定に `cookies_file` と `output` があるときは、Cookie も保存先も書かない。

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345
uv run fantia-downloader https://fantia.jp/posts/67890
uv run fantia-downloader https://fantia.jp/fanclubs/12345/posts
```

複数 URL は空白で続ける。

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 https://fantia.jp/posts/67890
```

新しい方から件数を限る。一覧を何ページまで見るかは別の上限である。`--max-pages 1` は先頭ページだけを見る。

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 -l 10
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --max-pages 1
```

保存せず、新しいファイル数と既にあるファイル数だけをログに出す。

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --dry-run
uv run fantia-downloader https://fantia.jp/posts/67890 --dry-run
```

この実行だけ保存先、間隔、同時接続を変える。同じ項目が設定にあっても、コマンドの値が優先される。

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 -o D:/fantia --interval 1 --concurrency 1
```

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --include-thumb
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --deep-check
uv run fantia-downloader https://fantia.jp/fanclubs/12345 -v
```

`--include-thumb` は投稿サムネイルも保存する。`--deep-check` は既存ファイルを HEAD で確認する。`-v` は通信の詳細を出す。

メディアを共有フォルダへ置き、索引の SQLite だけローカルに分ける。

```powershell
uv run fantia-downloader https://fantia.jp/fanclubs/12345 -o //192.168.1.10/share/fantia --database D:/fantia/fantia-archive.sqlite
```

旧形式 `fanclub 12345` / `post 67890` も受け付ける。新規の呼び出しは URL にする。

同じ保存先に対する同時実行はできない。2本目はロックエラーで終了する。

### 保存先とビューワー

既定の保存先は `downloads` である。設定の `output` または `-o` で変えられる。

```text
downloads/
  fantia-archive.sqlite
  fanclub_12345/
    index.html
    texts.json
    viewer/
      post_67890.js
      thumbs/67890/100_1.jpg
      vendor/
    post_67890/
      metadata.json
      100_1.jpg
      200_3.mp4
```

`index.html` をブラウザで開く。サーバーは不要である。ファンクラブ名、投稿日時、本文、画像、動画をそのフォルダだけで閲覧できる。投稿を数千件にしても、一覧は画面内の行だけを描画する。日付は日本時間で `2025年7月30日(水)` と出す。API が `Mon, 01 Jan 2024 00:00:00 +0900` のような文字列でも、同じ形に直す。

`texts.json` は `index.html` と同じ階層に置く。投稿のタイトルと、コンテンツごとのタイトル・本文を、一覧と同じ順でまとめる。本文は `metadata.json` のままで、`[image:…]` も残す。変更前の投稿タイトルは `title_history`、変更前のコンテンツは `revisions` として同じファイルに残す。空のタイトルと、空白だけの本文は書かない。タイトルが `post-body` のときも書かない。期限切れ・権限不足・不明・引き継ぎのコンテンツは、本文が無くても残し、`kind` を付ける。`skipped_contents` にあるものも同じ並びに足す。すでに `contents` へ入っている ID は重ねない。検索用に `index.html` へ入れる本文は、画像マーカーを除いて空白を畳んだ全文である。変更前のタイトルと本文も検索に含める。画面に出す本文は `viewer/post_{id}.js` の全文である。変更前は「以前のタイトル」「以前の本文」として畳んで出す。

一覧は新しい順で、月ごとに見出しを付ける。同じ日時は投稿 ID の大きい順、日付を読めない投稿は末尾の「日付なし」に置く。投稿 ID は一覧のタイトル横と、本文見出しの脇に出す。本文側の ID は `https://fantia.jp/posts/{id}` を別タブで開く。検索は投稿 ID にも当たる。

投稿リードの本文は各投稿の先頭に置く。その内部 ID `post-body` は画面に出さない。それ以外のコンテンツは、見出しの脇にコンテンツ ID を出す。権限不足などの ID は本文の下の件数に添える。カバー画像が無い投稿は、左の一覧に画像のプレースホルダを出す。

ビューワーの主な操作:

| 操作 | 結果 |
| --- | --- |
| 検索欄 | 投稿 ID、タイトル、タグ、本文全体を絞り込む |
| 年月 | その月の先頭投稿へ移動する |
| 一覧にフォーカスして J / K または ↑ / ↓ | 前後の投稿を開く |
| 画像クリック | 元ファイルを Viewer.js で拡大する。ホイールで拡大縮小でき、ファイル名、ファイルサイズ、ピクセル数を出す。← / → で移動し、Esc か背景クリックで閉じる |
| 動画サムネイル | その動画だけを Plyr で再生する。枠は動画の縦横比に合う。プレイヤーにフォーカスがあるとき、スペースで再生と一時停止 |
| アドレスの `#post_67890` | その投稿を開いた状態で読み直せる |

動画は画像と同じサムネイルとして並ぶ。クリックすると、その1本だけを Plyr で再生する。`.mp4` `.m4v` `.webm` は再生する。`.mov` は再生を試み、失敗したら「ファイルを開く」を出す。`.mkv` `.avi` `.wmv` `.mpeg` `.mpg` は最初から再生できない旨を出し、リンクで関連付けられたアプリから開ける。サムネイルは `ffmpeg` があるときだけ作る。無いときはプレースホルダを出す。拡大表示の Viewer.js と再生の Plyr は `viewer/vendor/` に同梱する。ページは外部へ取りに行かない。

知っている本文とファイルが手元に揃っている投稿には `complete` を付ける。権限を失ったあとの `locked` や `local_only`、引き継いだ本文も、実体があれば欠けに数えない。`skipped_contents` にだけ残り、ファイルも本文も無いブロックがある投稿と、載っているファイルがディスクに無い投稿には付けない。一覧では日付の横、本文では日付とメディア数の横に出す。コンテンツごとには出さない。

タグとお気に入り数は投稿詳細 API の `tags` と `likes_count` である。お気に入り数は一覧と本文の日付の横に `★4` のような枠付きで出す。タグは本文の上に並べ、押すとそのタグで絞り込む。`metadata.json` にまだ無い投稿では出さない。

画像の一覧、グリッド、本文中の画像は長辺 480px の JPEG サムネイルである。拡大したときだけ元ファイルを表示する。`metadata.json` が無い投稿は一覧に出ない。`--no-metadata` の保存先ではビューワーを組み立てられない。`--dry-run` では `index.html` と `texts.json` を書かない。

ファンクラブフォルダだけをコピーすれば、ビューワーも一緒に移動する。`viewer/` を消しても、次回のダウンロードか `migrate` で作り直す。

### 再開と検証と移行

もう一度同じ URL を実行すると、SQLite の索引と実ファイルを見て差分だけを取る。判定に使うのは、ファイルの存在、サイズ、クエリを除いた `source_url` である。タイトルが変わってもパスは変わらない。ファイルを手動で消すと、次回取り直す。

既存ファイルのリモート側メタデータ（ETag やサイズ）まで HEAD で見るのは `--deep-check` を付けたときだけである。

```bash
uv run fantia-downloader --verify -o downloads
uv run fantia-downloader --verify https://fantia.jp/fanclubs/12345
uv run fantia-downloader --verify https://fantia.jp/posts/67890
uv run fantia-downloader --verify -o downloads -l 100
```

`--verify` はダウンロードしない。DB 上で取得済みのファイルについて、サイズと sha256 を読み直す。不一致は `corrupt` になり、次回の通常実行で取り直す。sha256 が未登録なら、その場で計算して保存する。URL を渡すとそのファンクラブまたは投稿だけを検証する。`-l` は検証件数の上限になる。Cookie は要らない。

保存先に古い `{fanclub_id}_{名前}/{post_id}_{タイトル}/` が残っているときは、先に移行する。

```bash
uv run fantia-downloader migrate -o downloads --dry-run
uv run fantia-downloader migrate -o downloads
uv run fantia-downloader migrate -o downloads --hash
```

`--hash` は移行しながら sha256 も計算する。移行後の安定レイアウトに対してビューワーも更新する。`--dry-run` では移動もビューワー更新もしない。

### 設定ファイル

繰り返し使う保存先と Cookie のパスは TOML に書く。`_session_id` 本体は書かず、ファイルパスだけを書く。

- Windows: `%APPDATA%\fantia-downloader\config.toml`
- その他: `~/.config/fantia-downloader/config.toml`

```bash
uv run fantia-downloader --init-config
```

既にファイルがあると上書きしない。別パスで作るときは `--config PATH --init-config` とする。

```toml
cookies_file = "cookies.txt"
output = "downloads"
concurrency = 2
interval = 0.5
max_pages = 500
include_thumb = false
save_metadata = true
```

相対パスは `config.toml` のあるディレクトリが基準である。`cookies_file = "cookies.txt"` は、設定ファイルと同じフォルダの `cookies.txt` を指す。コマンドの `--cookies-file cookies.txt` とは別の場所である。同じ項目を CLI でも指定したときは、CLI が優先する。キーの一覧は [設定キー](#設定キー) にある。

設定を書いたあとは URL だけで実行する。保存先をこの1回だけ変えるときは `-o` を足す。別の設定ファイルを使うときは `--config` を先頭付近に置く。

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345
uv run fantia-downloader https://fantia.jp/fanclubs/12345 -o D:/other
uv run fantia-downloader --config D:/fantia/config.toml https://fantia.jp/fanclubs/12345
uv run fantia-downloader --version
```

Windows の TOML では、二重引用符の中の `\f` や `\n` が制御文字になる。UNC は `//192.168.1.10/share/fantia` と書く。バックスラッシュを使うなら単引用符の `'\\192.168.1.10\share\fantia'` にする。

NAS にメディアを置き、DB だけローカルに分けるときは `database` にローカルパスを書く。DB も NAS に置くなら `sqlite_journal_mode = "delete"` にする。WAL は SMB と相性が悪い。

### リファレンス

#### コマンド

```text
fantia-downloader [オプション] [TARGET ...]
fantia-downloader migrate [オプション]
fantia-downloader --init-config
fantia-downloader --version
```

`TARGET` は次のいずれかである。

| 形式 | 意味 |
| --- | --- |
| `https://fantia.jp/fanclubs/{id}` | そのファンクラブの投稿を順に取る |
| `https://fantia.jp/fanclubs/{id}/posts` | 上と同じ |
| `https://fantia.jp/posts/{id}` | 投稿を1件取る |
| `fanclub {id}` | 互換。ファンクラブ |
| `post {id}` | 互換。投稿1件 |

`TARGET` が要るのは通常のダウンロードである。`--init-config`、`migrate`、`--verify` は URL なしでも実行できる。`--verify` に URL を渡すと、そのファンクラブまたは投稿だけを検証する。

#### ダウンロードオプション

未指定の項目は、設定ファイルの値、それも無ければ括弧内の既定値を使う。

| オプション | 既定 | 説明 |
| --- | --- | --- |
| `--config PATH` | OS ごとの `config.toml` | 設定ファイル |
| `--init-config` | | サンプル設定を作って終了する。既存ファイルは上書きしない |
| `--cookies-file PATH` | [認証](#認証) の順で解決 | Netscape 形式または `_session_id` 1行。相対パスは実行時のカレントディレクトリ基準。`-` で標準入力。設定の `cookies_file` を使うときは付けない。`--cookies-from-browser` と同時には使えない |
| `--cookies-from-browser BROWSER[:PROFILE]` | | ログイン済みブラウザから `_session_id` を読む。`uv sync --extra browser` が必要 |
| `--save-cookies` | | ログイン確認後に Cookie をファイルへ保存する。`--verify` と同時には使えない |
| `-c` / `--cookie` | | 非推奨。値を直接渡す。ヘルプには出さない |
| `-o` / `--output PATH` | `downloads` | 保存先 |
| `--database PATH` | `{output}/fantia-archive.sqlite` | SQLite 索引 |
| `--concurrency N` | `2` | メディアの同時ダウンロード数。1 以上 |
| `--interval SEC` | `0.5` | リクエスト間隔（秒）。0 以上 |
| `--max-pages N` | `500` | ファンクラブ一覧のページ上限 |
| `-l` / `--limit N` | 無制限 | ファンクラブあたりの投稿数。`--verify` では検証件数 |
| `--dry-run` | | 計画だけ表示する。DB は読み取り専用。ビューワーは書かない |
| `--verify` | | 取得済みファイルのサイズと sha256 を検証する。ダウンロードしない |
| `--deep-check` | オフ | 既存ファイルにも HEAD でリモートのメタデータを確認する |
| `--include-thumb` | オフ | 投稿サムネイルも保存する |
| `--no-metadata` | | `metadata.json` を書かない。ビューワーの材料が無くなる |
| `-v` / `--verbose` | | デバッグログ |
| `--version` | | バージョンを表示して終了する |

#### migrate オプション

| オプション | 説明 |
| --- | --- |
| `--config PATH` | 設定ファイル |
| `-o` / `--output PATH` | 移行する保存先。既定は設定または `downloads` |
| `--database PATH` | SQLite 索引。既定は設定または `{output}/fantia-archive.sqlite` |
| `--dry-run` | 移動せず計画だけ表示する |
| `--hash` | 移行時に sha256 を計算して DB へ書く |
| `-v` / `--verbose` | デバッグログ |

#### 終了コード

| コード | 意味 |
| --- | --- |
| `0` | 完了。`--verify` で不一致が無いときも含む |
| `1` | ダウンロード失敗、検証の不一致、移行エラー、ロック取得失敗、入出力エラー |
| `2` | 認証または CSRF の失敗。Cookie の期限切れを疑う |
| `3` | 応答の構造が想定と違う。サイト仕様の変更の可能性がある |
| `130` | 中断（Ctrl+C）。中断時点までに保存できたファンクラブのビューワーは更新する |

個別の投稿が失敗しても、ファンクラブ巡回は続く。恒久エラーと再試行後の失敗は完了ログに件数が出て、終了コードは `1` になる。認証エラーと構造エラーはそこで全体を止める。

#### 認証

`_session_id` は次の順で決まる。上にある指定が優先される。

1. `--cookies-from-browser` または `--cookies-file`（同時指定はエラー）
2. 環境変数 `FANTIA_COOKIES_FILE`
3. 設定の `cookies_file`
4. デフォルトの `cookies.txt`
5. 環境変数 `FANTIA_SESSION_ID`
6. `-c` / `--cookie`

```bash
# bash
export FANTIA_COOKIES_FILE=~/.config/fantia-downloader/cookies.txt

# PowerShell
$env:FANTIA_COOKIES_FILE = "$env:APPDATA\fantia-downloader\cookies.txt"
```

`FANTIA_SESSION_ID` は子プロセスや CI のログに残りやすい。常用はファイルにする。Cookie ファイルは git、共有フォルダ、クラウドの公開領域に置かない。期限が切れたらブラウザで入り直し、同じ手順で更新する。

ファイルもブラウザも付けない実行は、上の 2 以降を使う。設定の `cookies_file` がある通常の運用はこれである。

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345
```

ブラウザからその場で読む。この形はファイルへ保存しない。

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --cookies-from-browser firefox
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --cookies-from-browser "chrome:Profile 1" --save-cookies
```

`--save-cookies` の書き込み先は、`FANTIA_COOKIES_FILE`、設定の `cookies_file`、なければデフォルトパスである。

#### 設定キー

| キー | 型 | 既定 | 説明 |
| --- | --- | --- | --- |
| `cookies_file` | 文字列 | | Cookie ファイル。相対パスは設定ファイルのディレクトリ基準 |
| `output` | 文字列 | `downloads`（CLI 側） | 保存先。UNC は `//server/share/path` |
| `database` | 文字列 | `{output}/fantia-archive.sqlite` | SQLite のパス。NAS 運用ではローカルを推奨 |
| `sqlite_journal_mode` | `wal` または `delete` | `wal` | DB を SMB 上に置くときは `delete` |
| `concurrency` | 整数 ≥ 1 | `2` | メディアの同時ダウンロード数 |
| `interval` | 数値 ≥ 0 | `0.5` | リクエスト間隔（秒） |
| `max_pages` | 整数 ≥ 1 | `500` | 一覧ページの上限 |
| `include_thumb` | 真偽値 | `false` | 投稿サムネイルも保存する |
| `save_metadata` | 真偽値 | `true` | `metadata.json` を書く |
| `hash_max_bytes` | 整数 ≥ 1 | 無制限 | このバイト数を超えるファイルは取得時の sha256 を省略する |

表に無いキーは読み飛ばす。型が違う値は起動時にエラーになる。

#### ディレクトリ

```text
{output}/
  fantia-archive.sqlite
  fanclub_{fanclub_id}/
    index.html
    texts.json
    viewer/post_{post_id}.js
    viewer/thumbs/{post_id}/{stem}.jpg
    viewer/vendor/
    post_{post_id}/
      metadata.json
      {content_id}_{file_id}[_{名前}].{ext}
```

ID は数字だけである。表示名やタイトルが変わってもディレクトリ名は変わらない。`viewer/` は投稿ディレクトリではない。`migrate` はここをメディアとして登録しない。Windows が作る `Thumbs.db` と `ehthumbs.db` もメディアにせず、ビューワーにも出さない。

取得対象は次のとおりである。

| 種類 | 保存するもの |
| --- | --- |
| フォトギャラリー | 各画像。ギャラリー全体の ZIP 用 `download_uri` は取らない |
| ブログ | 本文と、本文中の画像。画像位置は `[image:{file_id}]` |
| 投稿リード | `content_id` が `post-body` の本文。`contents` の先頭に置く。画面にはこの ID を出さない |
| ファイル添付 | 画像・動画・その他。拡張子が無くても `file` カテゴリは保存する |
| サムネイル | `--include-thumb` または `include_thumb = true` のときだけ |

ブログの `comment` は Quill Delta をプレーンテキストへ畳む。それ以外の `comment` はそのまま `text` に残す。空の本文はキー自体を書かない。

#### metadata.json

投稿ディレクトリに1つある。ビューワーと、権限を失ったあとの対応表の両方の材料である。

```json
{
  "post_id": "67890",
  "title": "タイトル",
  "posted_at": "2024-03-12T12:00:00.000+09:00",
  "fanclub_id": "12345",
  "fanclub_name": "ファンクラブ名",
  "tags": ["夏", "海"],
  "likes_count": 12,
  "skipped_contents": [
    {"content_id": "300", "status": "plan_only", "kind": "locked"}
  ],
  "contents": [
    {
      "content_id": "post-body",
      "category": "blog",
      "title": "",
      "visible_status": "visible",
      "kind": "visible",
      "text": "本文\n[image:9]\n続き",
      "text_source": "current",
      "files": []
    },
    {
      "content_id": "100",
      "category": "photo_gallery",
      "title": "",
      "visible_status": "visible",
      "kind": "visible",
      "files": [
        {
          "file_id": "1",
          "url": "https://example.example/100_1.jpg",
          "local_filename": "100_1.jpg",
          "relative_path": "fanclub_12345/post_67890/100_1.jpg",
          "availability": "current"
        }
      ]
    }
  ],
  "raw_keys": ["id", "title"]
}
```

`url` はクエリを除いた参照用である。署名付きのトークンは残さない。

`tags` はタグ名だけを、API の並びで重複を除いて入れる。`likes_count` は取得時点のいいね数で、画面上のお気に入り件数である。応答に整数が無いときは `null` とする。どちらも再実行のたびに上書きする。

`title_history` は、投稿タイトルが変わったときの変更前である。`contents[].revisions` は、そのコンテンツのタイトルまたは本文が変わったときの変更前である。どちらも古い順に足す。各要素の `recorded_at` は差を検知して書き込んだ時刻であり、投稿者が編集した時刻ではない。同じ値の再取得では増やさない。変更前が空のときは残さない。最新と同じスナップショットが末尾にあるときは取り除く。

`files[].availability`

| 値 | 意味 |
| --- | --- |
| `current` | 今回の応答に含まれ、保存対象になっている |
| `local_only` | 今回の応答には無いが、DB 上 `ok` かつ実ファイルがある過去取得分 |

プランをやめたあとに再実行しても、手元にあるファイルの対応表は消えない。本文は今回の応答があれば `text_source: current` で上書きする。応答に本文が無いときは、直前の `metadata.json` から `text_source: retained` として引き継ぐ。そのとき `revisions` も残す。API から消えたがファイルまたは本文が残っているコンテンツは `kind: retained` である。

`contents[].kind` は `visible`、`locked`、`expired`、`unknown`、`retained` のいずれかである。

#### skipped_contents

今回 `visible` でなく、ファイルも本文も `contents` に残らなかった `post_contents` の権限ログである。ダウンロードはしない。手元に残ったファイルと本文は `contents` だけに置き、同じ ID はここへ書かない。既存ファイルを差分スキップした件数（完了ログの `skipped_existing`）とは別である。

| フィールド | 意味 |
| --- | --- |
| `content_id` | コンテンツ ID |
| `status` | API の `visible_status`。空なら `(empty)` |
| `kind` | 下表の分類 |
| `title` | API のタイトル。空なら書かない |

| kind | 意味 | status の例 |
| --- | --- | --- |
| `locked` | 既知の権限不足・非公開 | `uncatchable`, `catchable`, `invisible`, `locked`, `members_only`, `plan_only` |
| `expired` | 閲覧期限切れ | `expired` |
| `unknown` | 未対応、または status 欠落 | 新しいステータス、空文字 |

`catchable` は上位プラン向けで、応答にファイル URL は付かない。`uncatchable` と同じ権限不足として数える。

`skipped_contents` は毎回、今回の権限状態で書き直す。ファイルも本文も無いロック済み・期限切れは、ここだけに残る。期限切れでタイトルがあるものは、ビューワーの本文にコンテンツ ID とタイトルを出す。中身のファイルは出さない。件数は `contents` に無い ID だけを本文の下に出す。すでに `contents` へ入っている ID は、古い `metadata.json` でも件数に足さない。完了ログの「権限不足スキップ」「期限切れスキップ」「unknown_visibility」は API 応答の件数であり、この配列の長さとは別である。`expired` は既知の状態なので、仕様変更の警告には含めない。`unknown` が増えたら、サイト側の変更を疑う。

#### 索引データベース

`fantia-archive.sqlite` が差分判定の索引である。メディアの状態は次のとおりである。

| status | 意味 |
| --- | --- |
| `ok` | 取得済み。サイズと、計算していれば sha256 を持つ |
| `failed` | 取得に失敗した |
| `partial` | 途中までしか書いていない |
| `missing` | `--verify` で実ファイルが無かった |
| `corrupt` | `--verify` でサイズまたは sha256 が一致しなかった |

`corrupt` と `missing` は次回の通常実行で取り直す。`hash_max_bytes` を超えて sha256 を省略したファイルは、`--verify` のときに計算して埋める。

同じ `output` を複数プロセスで同時に更新することはできない。ロックを取れなければ終了コード `1` で止まる。

### 仕組み

公開されたファンクラブ一括取得 API は確認していない。投稿一覧の HTML と、Web 内部 API を組み合わせている。

1. [認証](#認証) の順で `_session_id` を解決する
2. トップページから CSRF を取り、`/api/v1/me` でログインを確認する
3. `/fanclubs/{id}/posts?page=N` の HTML から投稿 ID を集める。空ページ、既出の ID、または `--max-pages` で終わる
4. `/api/v1/posts/{id}` から `post_contents` を取る。CSRF は再利用し、403 のときだけ取り直して1回再試行する
5. 安定 ID のパスへ保存し、SQLite にパス・サイズ・sha256 を記録する
6. `metadata.json` を書き、最後にそのファンクラブの `index.html` と `texts.json` を作り直す

中断しても、そこまでに保存したファンクラブのビューワーは更新する。

### 注意

- 非公式の自動化ツールである。Fantia の利用規約で許可されていない可能性がある。アカウント制限などのリスクを理解したうえで、自己責任で使うこと
- 非公開の Web 内部 API に依存している。仕様が変わると動かなくなる
- 取得できるのは、そのアカウントで見られるコンテンツだけである
- 利用規約と著作権を守ること。ダウンロードしたファイルを再配布しないこと
- 間隔と同時接続を極端に上げないこと。既定は 0.5 秒間隔、同時 2 本である
