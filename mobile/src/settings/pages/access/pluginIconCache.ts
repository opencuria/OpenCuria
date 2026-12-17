import { Directory, File, Paths } from "expo-file-system";
import { shrinkIcon } from "../../../apps/appIcons";
import { rasterizeSvg } from "./svgRaster";

/** Edge of list icons in pixels: sharp at 44 points on 3× screens. */
const LIST_ICON_PIXELS = 144;

/** A plugin icon to show: the plugin and the absolute URL of its icon. */
export interface PluginIconSource {
  pluginId: string;
  url: string;
}

async function downloadPublic(url: string, target: File): Promise<void> {
  await File.downloadFileAsync(url, target, { idempotent: true });
}

/** Whether an icon file is SVG markup (the server stores SVG or PNG). */
async function isSvg(file: File): Promise<boolean> {
  const head = (await file.text()).slice(0, 256).trimStart();
  return head.startsWith("<svg") || head.startsWith("<?xml");
}

/**
 * A PNG of the icon for native lists. The image manipulator decodes no SVG,
 * so SVG is drawn by react-native-svg (`rasterizeSvg`).
 */
async function rasterizeIcon(
  source: File,
  target: File,
): Promise<boolean> {
  if (!(await isSvg(source)))
    return shrinkIcon(source.uri, target, LIST_ICON_PIXELS);
  const png = await rasterizeSvg(await source.text(), LIST_ICON_PIXELS);
  if (!png) return false;
  target.create({ overwrite: true });
  target.write(png, { encoding: "base64" });
  return true;
}

/** The content hash in `…/plugins/icons/<sha256>/`, which names the cached copy. */
function iconHash(url: string): string | null {
  return /\/plugins\/icons\/([0-9a-f]{64})\/?$/.exec(url)?.[1] ?? null;
}

/**
 * Small PNG copies of plugin icons for native lists, in the app's cache.
 * Icons are public and named by their content hash, so a cached copy never
 * goes stale. An icon the device cannot decode leaves the row's symbol.
 */
export class PluginIconCache {
  private readonly pending = new Map<string, Promise<string | null>>();

  constructor(
    private readonly directory: Directory = new Directory(
      Paths.cache,
      "opencuria-plugin-icons",
    ),
    private readonly shrink: (
      source: File,
      target: File,
    ) => Promise<boolean> = rasterizeIcon,
    private readonly download: (
      url: string,
      target: File,
    ) => Promise<void> = downloadPublic,
  ) {}

  /** `file://` URIs of the icons by plugin id; makes missing ones. */
  async icons(sources: PluginIconSource[]): Promise<Record<string, string>> {
    const icons: Record<string, string> = {};
    for (const source of sources) {
      const uri = await this.icon(source.url);
      if (uri) icons[source.pluginId] = uri;
    }
    return icons;
  }

  private icon(url: string): Promise<string | null> {
    const hash = iconHash(url);
    if (!hash) return Promise.resolve(null);
    const target = new File(this.directory, `${hash}.png`);
    if (target.exists) return Promise.resolve(target.uri);
    let flight = this.pending.get(hash);
    if (!flight) {
      flight = this.make(url, target, hash).finally(() =>
        this.pending.delete(hash),
      );
      this.pending.set(hash, flight);
    }
    return flight;
  }

  private async make(
    url: string,
    target: File,
    hash: string,
  ): Promise<string | null> {
    if (!this.directory.exists)
      this.directory.create({ intermediates: true, idempotent: true });
    const download = new File(this.directory, `${hash}.download`);
    try {
      await this.download(url, download);
      return (await this.shrink(download, target)) ? target.uri : null;
    } catch {
      return null;
    } finally {
      if (download.exists) download.delete();
    }
  }
}

let shared: PluginIconCache | null = null;

/** The app-wide cache of plugin icons. */
export function pluginIconCache(): PluginIconCache {
  shared ??= new PluginIconCache();
  return shared;
}
