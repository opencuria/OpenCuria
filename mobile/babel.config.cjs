const iconImports = require("./plugins/babelIconImports");

module.exports = function (api) {
  // Only for the app itself: tests mock the icon package as a whole.
  const plugins = api.env("test") ? [] : [iconImports];
  return { presets: ["babel-preset-expo"], plugins };
};
