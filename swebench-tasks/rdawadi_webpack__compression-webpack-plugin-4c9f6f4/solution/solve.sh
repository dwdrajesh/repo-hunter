#!/bin/bash
set -e
cd /app

# Fix the typedef
sed -i 's/@typedef {boolean | "keep-source-map"} DeleteOriginalAssets/@typedef {boolean | "keep-source-map" | {include?: RegExp | RegExp[], exclude?: RegExp | RegExp[]}} DeleteOriginalAssets/' src/index.js

# Fix the deletion logic
node -e "
const fs = require('fs');
let code = fs.readFileSync('src/index.js', 'utf8');

const oldBlock = \`if (this.options.deleteOriginalAssets) {
            if (this.options.deleteOriginalAssets === \"keep-source-map\") {
              compilation.updateAsset(name, source, {
                // @ts-ignore
                related: { sourceMap: null },
              });
            }

            compilation.deleteAsset(name);\`;

const newBlock = \`if (this.options.deleteOriginalAssets) {
            if (this.options.deleteOriginalAssets === \"keep-source-map\") {
              compilation.updateAsset(name, source, {
                // @ts-ignore
                related: { sourceMap: null },
              });
              compilation.deleteAsset(name);
            } else if (
              typeof this.options.deleteOriginalAssets === \"object\" &&
              this.options.deleteOriginalAssets !== null &&
              !(this.options.deleteOriginalAssets instanceof RegExp)
            ) {
              const opts = this.options.deleteOriginalAssets;
              const includePatterns = opts.include
                ? (Array.isArray(opts.include) ? opts.include : [opts.include])
                : null;
              const excludePatterns = opts.exclude
                ? (Array.isArray(opts.exclude) ? opts.exclude : [opts.exclude])
                : [];

              const isExcluded = excludePatterns.some((re) => re.test(name));
              if (isExcluded) {
                // excluded — keep the asset
              } else if (includePatterns === null) {
                // no include specified, exclude-only mode — delete non-excluded
                compilation.deleteAsset(name);
              } else {
                const isIncluded = includePatterns.some((re) => re.test(name));
                if (isIncluded) {
                  compilation.deleteAsset(name);
                }
              }
            } else {
              compilation.deleteAsset(name);
            }\`;

code = code.replace(oldBlock, newBlock);
fs.writeFileSync('src/index.js', code);
"

# Fix options.json
node -e "
const fs = require('fs');
let schema = JSON.parse(fs.readFileSync('src/options.json', 'utf8'));
const doa = schema.properties.deleteOriginalAssets.anyOf;
const enumIdx = doa.findIndex(e => e.enum);
doa.splice(enumIdx, 0, {
  type: 'object',
  additionalProperties: false,
  properties: {
    include: {
      anyOf: [
        { instanceof: 'RegExp' },
        { type: 'array', items: { instanceof: 'RegExp' } }
      ]
    },
    exclude: {
      anyOf: [
        { instanceof: 'RegExp' },
        { type: 'array', items: { instanceof: 'RegExp' } }
      ]
    }
  }
});
fs.writeFileSync('src/options.json', JSON.stringify(schema, null, 2) + '\n');
"

echo "Solution applied"
