# TTSForge examples

These examples use TTSForge's CLI and Readio's public workflow gateway. Rendering
requires a Readio engine integration and FFmpeg/FFprobe; see
[Installation](../docs/installation.md) first.

## Reproducible small-book workflow

Create a tiny, original, DRM-free two-chapter EPUB with a title and author. The story
text is authored in `create_sample_epub.py` and is not copied from a published book.

```sh
python examples/create_sample_epub.py ./small-original.epub
ttsforge list ./small-original.epub
ttsforge convert ./small-original.epub
```

`convert` guides an interactive user through available chapters, language, and
engine/target/voice setup. It shows a preflight and requests confirmation before
synthesis. The default output is `small-original.m4b`; its chapters follow the EPUB
selection. The project saves the setup for retries. The script only writes the EPUB path
you pass and does not install packages or download models.

If using the base-only installation, the first two commands work, but conversion cannot
synthesize until a Readio integration and FFmpeg/FFprobe are installed. For a verified
Kokoro route and current limitations, see [Installation](../docs/installation.md) and
[Troubleshooting](../docs/troubleshooting.md).

## Inspect a source

```sh
ttsforge list ./small-original.epub
ttsforge info ./small-original.epub
```

These commands inspect the EPUB without creating a project.

## Choose chapters and output

```sh
ttsforge convert ./small-original.epub --chapters 1-2 \
  --output ./audio/small-original.m4b
```

TTSForge never replaces an existing M4B unless `--replace-output` is explicitly
supplied. `--rebuild-from` requests workflow rebuilding and is independent from output
replacement.

## Additional narrations

After the first project has a saved setup, create and render another narration:

```sh
ttsforge narration create ./small-original.ttsforge --name "Second narrator" \
  --engine kokoro --target v1.0 --voice af_heart
ttsforge narration list ./small-original.ttsforge
ttsforge narration render ./small-original.ttsforge NARRATION_ID
```

Use the narration identifier printed by the create/list command. The Kokoro values are
an example, not a guarantee of availability on every system. See
[Engine and voice discovery](../docs/voices.md).

## Python integrations

Use `readio.api` directly for typed workflow operations. TTSForge's adapter is an
internal implementation boundary, not a second public synthesis API. See the
[TTSForge API guide](../docs/api/index.md) and
[Readio API guide](https://github.com/buchwandler/readio/blob/main/docs/api.md).
