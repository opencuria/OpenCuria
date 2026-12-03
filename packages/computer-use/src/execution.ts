/** One running `js` call: its bounded output, driver operations and result. */

import { randomUUID } from "node:crypto";
import type {
  CallToolResult,
  ContentBlock,
  ImageContent,
  TextContent,
} from "@modelcontextprotocol/sdk/types.js";
import {
  CuaError,
  MAX_IMAGE_BYTES,
  MAX_RESULT_BYTES,
  MAX_TEXT_BYTES,
  errorResult,
  type RuntimeContext,
} from "./protocol.js";

/** Failures after which the agent still needs what the code printed. */
const KEEPS_OUTPUT = new Set(["JAVASCRIPT_ERROR", "TIMEOUT"]);
const IMAGES_OMITTED =
  "[Image omitted: a call returns at most two images totalling 4 MiB; use maxDimension or region for smaller ones.]";

export class Execution {
  readonly id = randomUUID();
  readonly content: ContentBlock[] = [];
  /** The driver's `begin` for this call, sent with its first operation. */
  nativeBegin: Promise<unknown> | undefined;
  readonly operations = new Set<Promise<void>>();
  private textBytes = 0;
  private imageBytes = 0;
  private imageCount = 0;
  private imagesOmitted = false;
  private readonly textChannels = new Map<string | undefined, TextContent>();

  constructor(
    readonly context: RuntimeContext,
    /** End the call; the first call wins. */
    readonly finish: (error?: Error) => void,
  ) {}

  add(content: ContentBlock, name?: string): void {
    if (content.type === "text") this.addText(content.text, name);
    else if (content.type === "image") this.addImage(content);
  }

  private addText(value: string, name: string | undefined): void {
    const remaining = MAX_TEXT_BYTES - this.textBytes;
    const text = Buffer.from(value)
      .subarray(0, Math.max(0, remaining))
      .toString("utf8");
    if (!text) return;
    this.textBytes += Buffer.byteLength(text);
    const channel = this.textChannels.get(name);
    if (!channel) {
      const block = { type: "text" as const, text };
      this.textChannels.set(name, block);
      this.content.push(block);
      return;
    }
    // Separate consecutive CUA observations (state, find, waitFor) by lines.
    const separate =
      name?.startsWith("cua.") && channel.text && !channel.text.endsWith("\n");
    channel.text += separate ? `\n${text}` : text;
  }

  /**
   * Leave out further images instead of failing: the code keeps running and
   * its state survives.
   */
  private addImage(image: ImageContent): void {
    const size = Buffer.byteLength(image.data, "base64");
    if (this.imageCount >= 2 || this.imageBytes + size > MAX_IMAGE_BYTES) {
      if (!this.imagesOmitted) this.addText(IMAGES_OMITTED, "cua.notice");
      this.imagesOmitted = true;
      return;
    }
    this.imageCount += 1;
    this.imageBytes += size;
    this.content.push(image);
  }

  /** The tool result: the output, or the error with the output it keeps. */
  result(error: Error | undefined, startedAt: number): CallToolResult {
    const result: CallToolResult = error
      ? errorResult(error)
      : {
          content: this.content.length
            ? this.content
            : [{ type: "text", text: "" }],
          isError: false,
        };
    if (
      error instanceof CuaError &&
      KEEPS_OUTPUT.has(error.code) &&
      this.content.length
    ) {
      result.content = [...this.content, ...result.content];
    }
    result._meta = {
      ...result._meta,
      "codex/nodeReplExecutionDurationMs": Math.round(
        performance.now() - startedAt,
      ),
    };
    if (Buffer.byteLength(JSON.stringify(result)) > MAX_RESULT_BYTES)
      return errorResult(
        new CuaError(
          "OUTPUT_LIMIT",
          "Computer use response exceeded 6 MiB",
          "possible",
        ),
      );
    return result;
  }
}
