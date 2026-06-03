#!/bin/bash
set -e
cd /app

# Add tests for include/exclude object deleteOriginalAssets
node -e "
const fs = require('fs');
let content = fs.readFileSync('test/deleteOriginalAssets.test.js', 'utf8');

if (!content.includes('include pattern')) {
  const newTests = \`
  it('should delete only assets matching include pattern', async () => {
    new CompressionPlugin({
      minRatio: 1,
      deleteOriginalAssets: { include: /\\\\.js\$/ },
    }).apply(compiler);

    const stats = await compile(compiler);
    const assets = getAssetsNameAndSize(stats, compiler);
    const names = assets.map(a => a[0]);

    // JS originals deleted, only .gz remain
    expect(names.some(n => n.endsWith('.js') && !n.endsWith('.js.gz'))).toBe(false);
    // Non-JS originals kept
    expect(names.some(n => n.endsWith('.png'))).toBe(true);
    expect(names.some(n => n.endsWith('.svg'))).toBe(true);
    expect(getErrors(stats)).toMatchSnapshot('errors');
  });

  it('should keep assets matching exclude pattern', async () => {
    new CompressionPlugin({
      minRatio: 1,
      deleteOriginalAssets: { exclude: /\\\\.(png|svg)\$/ },
    }).apply(compiler);

    const stats = await compile(compiler);
    const assets = getAssetsNameAndSize(stats, compiler);
    const names = assets.map(a => a[0]);

    // PNG and SVG originals kept
    expect(names.some(n => n.endsWith('.png'))).toBe(true);
    expect(names.some(n => n.endsWith('.svg'))).toBe(true);
    // JS originals deleted (not excluded)
    expect(names.some(n => n.endsWith('.js') && !n.endsWith('.js.gz'))).toBe(false);
    expect(getErrors(stats)).toMatchSnapshot('errors');
  });

  it('should let exclude override include', async () => {
    new CompressionPlugin({
      minRatio: 1,
      deleteOriginalAssets: {
        include: /\\\\.(js|png)\$/,
        exclude: /\\\\.png\$/
      },
    }).apply(compiler);

    const stats = await compile(compiler);
    const assets = getAssetsNameAndSize(stats, compiler);
    const names = assets.map(a => a[0]);

    // JS originals deleted (included, not excluded)
    expect(names.some(n => n.endsWith('.js') && !n.endsWith('.js.gz'))).toBe(false);
    // PNG originals kept (excluded overrides include)
    expect(names.some(n => n.endsWith('.png'))).toBe(true);
    expect(getErrors(stats)).toMatchSnapshot('errors');
  });
\`;

  content = content.replace(
    'it(\"should work and report errors on duplicate assets\"',
    newTests + '\\n  it(\"should work and report errors on duplicate assets\"'
  );
  fs.writeFileSync('test/deleteOriginalAssets.test.js', content);
}
"

# Run the tests
npx jest test/deleteOriginalAssets.test.js test/validate-options.test.js --no-coverage --updateSnapshot 2>&1
