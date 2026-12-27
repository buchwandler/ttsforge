# Audio retention and cleanup

TTSForge can remove generated intermediate audio after a verified final export. The
final audiobook, project setup, source document, reports, manifests, receipts, plans,
shared synthesis cache, and provenance are not cleanup candidates.

## Retention policies

`final`, `rendered`, and `all` describe which generated audio to keep:

| Policy     | Rendered speech               | Composed chapter audio        | Final audiobook |
| ---------- | ----------------------------- | ----------------------------- | --------------- |
| `final`    | Remove eligible intermediates | Remove eligible intermediates | Keep            |
| `rendered` | Keep                          | Remove eligible intermediates | Keep            |
| `all`      | Keep                          | Keep                          | Keep            |

For interactive `convert`, TTSForge asks for a retention choice on every invocation,
including when a verified final output may be reused. The prompt defaults to the saved
project preference. Without a saved preference, a new project defaults to `final` and an
existing project defaults to `all`.

For non-interactive or JSON conversion, the policy is the explicit `--keep-audio` value,
then the saved preference, then `all`. A choice is persisted only after the interactive
conversion is confirmed or when a non-interactive invocation explicitly supplies
`--keep-audio`. Cancellation and `--dry-run` do not save a new preference.

```bash
ttsforge convert novel.epub --keep-audio final
ttsforge convert novel.epub --keep-audio rendered --non-interactive
```

## Inspect storage

`storage` inspects owner-verified generated intermediates and the final-output receipt.
It is read-only.

```bash
ttsforge storage novel.ttsforge
ttsforge storage novel.ttsforge --narration NARRATION_ID --json
```

The command reports the selected setup, artifact ownership and availability, and
eligible reclaimable bytes. It does not scan by file extension or modify project files.

## Clean manually

`clean` plans cleanup for the saved project setup. The policy defaults to the saved
preference or `all` if none exists. An explicit `--keep-audio` applies only to this
cleanup command and never changes the saved preference.

```bash
ttsforge clean novel.ttsforge --keep-audio final --dry-run
ttsforge clean novel.ttsforge --keep-audio final
ttsforge clean novel.ttsforge --narration NARRATION_ID --keep-audio rendered --yes
```

`--dry-run` displays the plan without removing audio. Otherwise, an interactive cleanup
asks for confirmation and defaults to no. A non-interactive cleanup also declines unless
`--yes` is supplied. `--yes` skips that confirmation. Policy `all` performs no cleanup.

Cleanup is fail-closed. Readio must verify the final export receipt, specialist
ownership reports must still match, and the workflow and output locks must be available.
Unverified, changed, shared, or out-of-scope artifacts are retained. Cleanup is
idempotent. After intermediates are pruned, Readio reuses the final audiobook only when
AudioExport verifies its receipt and VoiceRender confirms the selected intermediate
outputs are intentionally absent; otherwise the missing stage is rebuilt.
