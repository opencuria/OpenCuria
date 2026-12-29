import { describe, expect, it } from "vitest";

import type { HarnessMessage, HarnessPart } from "../src/harness";
import type { ProviderModel } from "../src/harnessModels";
import {
  formatMessageHoverLine,
  formatTokenCount,
  resolveMessageUsage,
  resolveSessionUsedTokens,
} from "../src/harnessUsage";
import { buildProviderModel } from "../src/harnessModels.fixtures";

function makePart(overrides: Partial<HarnessPart> = {}): HarnessPart {
  return {
    id: "part-1",
    session_id: "session-1",
    type: "step-finish",
    state: "completed",
    title: "",
    output: "",
    ...overrides,
  };
}

function makeMessage(overrides: Partial<HarnessMessage> = {}): HarnessMessage {
  return {
    id: "msg-1",
    session_id: "session-1",
    role: "assistant",
    content: "done",
    parts: [],
    ...overrides,
  };
}

describe("resolveMessageUsage", () => {
  it("prefers message-level cost and tokens", () => {
    const usage = resolveMessageUsage(
      makeMessage({
        cost: 0.0123,
        tokens: { prompt: 1204, completion: 318, total: 1522 },
        parts: [
          makePart({
            meta: {
              cost: 9,
              tokens: { prompt_tokens: 1, completion_tokens: 1 },
            },
          }),
        ],
      }),
    );
    expect(usage).toEqual({
      cost: 0.0123,
      promptTokens: 1204,
      completionTokens: 318,
    });
  });

  it("sums step-finish parts when message totals are empty", () => {
    const usage = resolveMessageUsage(
      makeMessage({
        parts: [
          makePart({
            id: "s1",
            meta: {
              cost: 0.01,
              tokens: { prompt_tokens: 10, completion_tokens: 4 },
            },
          }),
          makePart({
            id: "s2",
            meta: { cost: 0.0023, tokens: { prompt: 5, completion: 2 } },
          }),
        ],
      }),
    );
    expect(usage.cost).toBeCloseTo(0.0123);
    expect(usage.promptTokens).toBe(15);
    expect(usage.completionTokens).toBe(6);
  });

  it("reads tokens from compact timeline parts after reload", () => {
    expect(
      resolveMessageUsage(
        makeMessage({
          parts: [
            makePart({
              meta: {},
              display: {
                tokens: { prompt_tokens: 1204, completion_tokens: 318 },
              },
            }),
          ],
        }),
      ),
    ).toEqual({ cost: 0, promptTokens: 1204, completionTokens: 318 });
  });
});

const catalog: ProviderModel[] = [
  buildProviderModel({
    id: "acme/think",
    name: "Think",
    reasoning_efforts: ["low", "high"],
    default_effort: "high",
    supports_tools: true,
    context_length: 128_000,
    max_output_tokens: 16_384,
  }),
];

describe("formatMessageHoverLine", () => {
  it("joins catalog name, effort, and usage", () => {
    expect(
      formatMessageHoverLine(
        makeMessage({
          model: "acme/think",
          reasoning_effort: "high",
          cost: 0.0123,
          tokens: { prompt: 1204, completion: 318, total: 1522 },
        }),
        catalog,
      ),
    ).toBe("Think · High · $0.0123 · 1,204 in · 318 out");
  });
});

describe("resolveSessionUsedTokens", () => {
  it("prefers the last step-finish part over message totals", () => {
    const tokens = resolveSessionUsedTokens([
      makeMessage({
        tokens: { prompt: 900, completion: 100 },
        parts: [
          makePart({
            id: "s1",
            meta: { tokens: { prompt_tokens: 40, completion_tokens: 10 } },
          }),
          makePart({
            id: "s2",
            meta: { tokens: { prompt: 30, completion: 5 } },
          }),
        ],
      }),
    ]);
    expect(tokens).toEqual({ promptTokens: 30, completionTokens: 5, used: 35 });
  });

  it("uses the last compact timeline step, not accumulated message totals", () => {
    const usage = resolveSessionUsedTokens([
      makeMessage({
        model: "chatgpt/gpt-6.1-sol",
        tokens: { prompt: 300_000, completion: 15_000, total: 315_000 },
        parts: [
          makePart({
            id: "s1",
            meta: {},
            display: {
              step: 1,
              tokens: { prompt_tokens: 120_000, completion_tokens: 6_000 },
            },
          }),
          makePart({
            id: "s2",
            meta: {},
            display: {
              step: 2,
              tokens: {
                prompt_tokens: 180_000,
                completion_tokens: 9_000,
                total_tokens: 189_000,
              },
            },
          }),
        ],
      }),
    ]);
    expect(usage).toEqual({
      used: 189_000,
      promptTokens: 180_000,
      completionTokens: 9_000,
    });
  });

  it("ignores malformed or non-finite timeline usage without using accumulated totals", () => {
    for (const tokens of [
      undefined,
      "invalid",
      { prompt_tokens: NaN, completion_tokens: Infinity },
    ]) {
      const usage = resolveSessionUsedTokens([
        makeMessage({
          tokens: { prompt: 900, completion: 100 },
          parts: [makePart({ display: { tokens } })],
        }),
      ]);
      expect(usage).toEqual({ promptTokens: 0, completionTokens: 0, used: 0 });
    }
  });
});

describe("runtime context", () => {
  it.each(["meta", "display"] as const)(
    "uses Codex runtime context from %s instead of cumulative tokens",
    (source) => {
      const usage = resolveSessionUsedTokens([
        makeMessage({
          tokens: { prompt: 300_000, completion: 15_000, total: 315_000 },
          parts: [
            makePart({
              [source]: {
                tokens: { prompt_tokens: 300_000, completion_tokens: 15_000 },
                context: {
                  prompt_tokens: 50_000,
                  completion_tokens: 1500,
                  total_tokens: 51_500,
                  context_length: 258_400,
                },
              },
            }),
          ],
        }),
      ]);
      expect(usage).toEqual({
        used: 51_500,
        limit: 258_400,
        promptTokens: 50_000,
        completionTokens: 1500,
      });
    },
  );

  it("keeps the last reported context when later steps report none", () => {
    const usage = resolveSessionUsedTokens([
      makeMessage({
        parts: [
          makePart({ id: "s1", meta: { context: { total_tokens: 40_000 } } }),
          makePart({
            id: "s2",
            meta: { tokens: { prompt: 5, completion: 1 } },
          }),
          makePart({ id: "s3", type: "step-start", state: "running" }),
        ],
      }),
    ]);
    expect(usage.used).toBe(40_000);
  });

  it("uses live context on the running step before an answer completes", () => {
    expect(
      resolveSessionUsedTokens([
        makeMessage({
          parts: [
            makePart({
              type: "step-start",
              state: "running",
              meta: {
                context: {
                  prompt_tokens: 50_000,
                  completion_tokens: 1500,
                  context_length: 258_400,
                },
              },
            }),
          ],
        }),
      ]),
    ).toEqual({
      used: 51_500,
      promptTokens: 50_000,
      completionTokens: 1500,
      limit: 258_400,
    });
  });

  it.each([null, "invalid", { total_tokens: Infinity, context_length: NaN }])(
    "keeps the existing token fallback for malformed context: %s",
    (context) => {
      expect(
        resolveSessionUsedTokens([
          makeMessage({
            parts: [
              makePart({
                meta: {
                  context,
                  tokens: { prompt_tokens: 40, completion_tokens: 10 },
                },
              }),
            ],
          }),
        ]),
      ).toEqual({ promptTokens: 40, completionTokens: 10, used: 50 });
    },
  );
});

describe("formatTokenCount", () => {
  it("abbreviates thousands and millions", () => {
    expect(formatTokenCount(950)).toBe("950");
    expect(formatTokenCount(82_150)).toBe("82.2K");
    expect(formatTokenCount(1_000_000)).toBe("1.0M");
    expect(formatTokenCount(-5)).toBe("0");
  });
});
