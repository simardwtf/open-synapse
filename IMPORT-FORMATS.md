# Synapse import-format findings

## Scope and safety

The mounted Windows NTFS volume was inspected read-only. No Razer source file was
modified, copied, executed, decrypted, or deserialized with unsafe mechanisms.
The candidate data below came from Synapse's RazerAppEngine Chromium profile.
Imports will cap source and decompressed sizes, parse only recognized formats,
and report unsupported data rather than guessing.

## Sources inspected

| Windows location | Format evidence | Recoverable data | Verdict |
|---|---|---|---|
| `%LOCALAPPDATA%\Razer\RazerAppEngine\User Data\Default\IndexedDB\https_apps.razer.com_0.indexeddb.leveldb` | Chromium LevelDB directory: `CURRENT`, `MANIFEST-000001`, `.log`, and `.ldb` files. Binary magic bytes were observed in the manifest/log records. Raw log records contain the `macros` collection and structured fields for macro IDs, names, keyboard scancodes, flags, delays, virtual-event kind, playback options, and profile references. | Macro event order and delays; macro names/IDs; potentially device/profile associations. | **Partial** — enough evidence to build a bounded, read-only LevelDB extraction path for macros. Profile, binding, DPI, polling, and lighting records still require source-specific mapping evidence; nothing will be inferred. |
| `%LOCALAPPDATA%\Razer\RazerAppEngine\User Data\Default\Local Storage\leveldb` | Chromium LevelDB directory with `CURRENT`, `MANIFEST-000001`, `.log`, and `.ldb` records. | Candidate browser local-storage state only; no profile/macro record was established in this inspection. | **Not possible yet** — retain as a selectable source, but do not import until a record mapping is evidenced. |
| `%LOCALAPPDATA%\Razer\RazerAppEngine\User Data\Apps\Common\featureSettings.jws` | ASCII JWS compact serialization: exactly two `.` separators; header identifies `EdDSA`; payload is base64url JSON feature flags. | Application feature flags only. | **Not possible** for user settings — it is not a profile or macro export. The importer must not modify, forge, or bypass its signature. |
| `%LOCALAPPDATA%\Razer\RazerAppEngine\User Data\Default\Preferences` | Plain JSON; Electron media/spellcheck preferences. | No device profile, binding, macro, or performance data observed. | **Not possible** for configuration import. |
| `%LOCALAPPDATA%\Razer\RazerAppEngine\User Data\Default\Local State` | Plain JSON; Chromium `os_crypt` metadata. | Browser runtime metadata only. | **Not possible** for configuration import. Do not use encryption metadata to access protected data. |
| `ProgramData\Razer` and Razer installation directories | Driver/service/application payloads and logs. | Installation/runtime material; no export or profile format identified. | **Not possible** for configuration import. |

## Format conclusion

The useful source on this Windows installation is the RazerAppEngine IndexedDB
LevelDB. It is a known browser storage container, not an encrypted Synapse
export. Its records contain recoverable macro structure, but the complete
profile model has not yet been mapped. The importer must expose every
conversion as Imported, Approximated, or Skipped and must never modify the
source directory.

## Integrated source selection

The desktop app's Import settings action is being added as a **source selector**:
users choose export files or local-data folders themselves. Selection is
read-only and does not constitute import. Once parser support exists, the
selected sources will be analyzed in a dry run and presented for review before
canonical configuration is written.

## Next confirmation gate

Approve the LevelDB macro-only first import target, or add explicit Synapse
export files through the app's source selector. The importer architecture and
parser code wait for this confirmation so unsupported profile/binding data is
not guessed.
