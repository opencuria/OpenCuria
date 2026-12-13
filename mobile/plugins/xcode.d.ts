/** The part of the `xcode` package (no published types) the plugin tests use. */
declare module "xcode" {
  /** A parsed `project.pbxproj`: sections of objects by key. */
  export interface XcodeProject {
    hash: { project: { objects: Record<string, Record<string, unknown>> } };
  }

  const xcode: { project(path: string): XcodeProject };
  export default xcode;
}
