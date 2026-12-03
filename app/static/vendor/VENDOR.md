# Vendored frontend dependencies

These files are copied into the repository so the UI never fetches a CDN at
runtime and needs no JavaScript build step. Only the ES modules actually used by
`app/static/js/app.js` (and their import closure) are vendored.

| Package | Version | Upstream | License |
| --- | --- | --- | --- |
| `@material/web` | 2.5.0 | https://github.com/material-components/material-web | Apache-2.0 |
| `lit` | 3.3.1 | https://github.com/lit/lit | BSD-3-Clause |
| `lit-element` | 4.2.2 | https://github.com/lit/lit | BSD-3-Clause |
| `lit-html` | 3.3.3 | https://github.com/lit/lit | BSD-3-Clause |
| `@lit/reactive-element` | 2.1.2 | https://github.com/lit/lit | BSD-3-Clause |
| `tslib` | 2.8.1 | https://github.com/microsoft/tslib | 0BSD |

## Updating

```sh
npm install --save-exact @material/web@<version> lit@<version> tslib@<version>
```

Copy the production ES module files for the components used by the app plus
their resolved browser import closure into this directory, preserving the
package-relative paths (`@material/web/dialog/dialog.js`, `lit/index.js`, ...).
Then update the import map in `app/templates/base.html` and the versions above.
Each package's `LICENSE`/`LICENSE.txt` and `package.json` are kept beside its
files as provenance. Source maps, type declarations, Sass sources and unused
components are deliberately omitted.

Use each package's browser-native ESM build. In particular, map `tslib` to
`tslib/tslib.es6.js`; `tslib/tslib.js` is a CommonJS/UMD script with no ESM
exports, and `tslib/modules/index.js` only works under Node's CJS interop.
