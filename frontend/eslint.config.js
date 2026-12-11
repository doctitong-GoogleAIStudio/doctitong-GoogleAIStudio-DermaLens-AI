// https://docs.expo.dev/guides/using-eslint/
const { defineConfig } = require('eslint/config');
const expoConfig = require('eslint-config-expo/flat');

module.exports = defineConfig([
  expoConfig,
  {
    // Vendored upstream code (wildcard-match, ISC). Restyling it to our rules
    // would only make the next version bump harder to diff.
    ignores: ['dist/*', 'scripts/cmd-guard/vendor/*'],
  },
]);
