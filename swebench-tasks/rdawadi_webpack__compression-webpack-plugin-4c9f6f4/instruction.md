## Problem

The `compression-webpack-plugin`'s `deleteOriginalAssets` option is too coarse — it only supports `true` (delete all), `false` (keep all), or `"keep-source-map"` (delete all but keep source maps). 

Users need finer control. For example, when compressing a production bundle, they may want to:
- Delete JavaScript originals but keep images and fonts
- Keep source maps for debugging while deleting everything else that was compressed
- Apply different deletion rules based on filename patterns

## Task

Extend `deleteOriginalAssets` to accept an **object** with `include` and `exclude` properties, each accepting a RegExp or array of RegExps. The semantics should follow webpack's existing `test`/`include`/`exclude` pattern:

- If `include` is provided, only assets matching at least one include pattern are deleted
- If `exclude` is provided, assets matching any exclude pattern are kept regardless of `include`
- `exclude` takes priority over `include`
- If only `include` is specified, non-matching assets are kept
- If only `exclude` is specified, all assets except excluded ones are deleted

The existing behavior for `true`, `false`, and `"keep-source-map"` must remain unchanged. Schema validation should reject invalid object shapes.
