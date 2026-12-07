import { describe, expect, it } from "vitest";
import type {
  HarnessQuestionRequest,
  HarnessScheduledMessage,
  HarnessTodo,
} from "@opencuria/chat-core/harness";
import { buildScheduledMessage } from "@opencuria/chat-core/harness.fixtures";
import {
  EMPTY_MESSAGES,
  EMPTY_SCHEDULED,
  EMPTY_STEERS,
  EMPTY_TODOS,
  cloneQuestionRequest,
  cloneScheduledMessage,
  cloneSession,
  cloneTodo,
  freezeMessages,
  freezeTree,
} from "./chatSnapshot";
import { message, session } from "./chatController.fixtures";

describe("chatSnapshot", () => {
  it("shares frozen empty lists", () => {
    for (const empty of [
      EMPTY_MESSAGES,
      EMPTY_TODOS,
      EMPTY_STEERS,
      EMPTY_SCHEDULED,
    ]) {
      expect(empty).toEqual([]);
      expect(Object.isFrozen(empty)).toBe(true);
    }
  });

  it("freezes a tree deeply and leaves primitives alone", () => {
    const tree = { a: { b: [1, { c: "x" }] }, d: null };
    expect(freezeTree(tree)).toBe(tree);
    expect(Object.isFrozen(tree.a.b[1])).toBe(true);
    expect(Object.isFrozen(tree.a.b)).toBe(true);
    expect(freezeTree(null)).toBeNull();
    expect(freezeTree("text")).toBe("text");
    // An already frozen node is not walked again.
    const inner = { e: {} };
    const frozen = Object.freeze({ inner });
    freezeTree(frozen);
    expect(Object.isFrozen(inner)).toBe(false);
  });

  it("freezes messages with their parts", () => {
    const reply = {
      ...message("a1", "assistant", "Done"),
      parts: [
        {
          id: "p1",
          session_id: "root",
          type: "text" as const,
          state: "completed" as const,
          title: "",
          output: "Done",
        },
      ],
    };
    const list = freezeMessages([reply]);
    expect(Object.isFrozen(list)).toBe(true);
    expect(Object.isFrozen(list[0]?.parts[0])).toBe(true);
    expect(() => {
      Reflect.apply(Array.prototype.push, list, [reply]);
    }).toThrow(TypeError);
  });

  it("copies sessions, todos, scheduled messages and questions apart from their source", () => {
    const original = session("root", { skill_ids: ["s1"] });
    const copy = cloneSession(original);
    expect(copy).toEqual(original);
    copy.skill_ids.push("s2");
    copy.tokens["input"] = 999;
    expect(original.skill_ids).toEqual(["s1"]);
    expect(original.tokens["input"]).not.toBe(999);

    const todo: HarnessTodo = {
      id: "t1",
      content: "Test",
      status: "pending",
      priority: "medium",
      order: 0,
    };
    expect(cloneTodo(todo)).toEqual(todo);
    expect(cloneTodo(todo)).not.toBe(todo);

    const scheduled: HarnessScheduledMessage = buildScheduledMessage({
      skill_ids: ["s1"],
    });
    const scheduledCopy = cloneScheduledMessage(scheduled);
    scheduledCopy.skill_ids.push("s2");
    expect(scheduled.skill_ids).toEqual(["s1"]);

    const question: HarnessQuestionRequest = {
      request_id: "q1",
      session_id: "root",
      workspace_id: "workspace-a",
      status: "pending",
      questions: [
        { question: "Branch?", options: [{ label: "main" }] },
        { question: "Why?" },
      ],
    };
    const questionCopy = cloneQuestionRequest(question);
    expect(questionCopy).toEqual(question);
    expect(questionCopy.questions[1]).not.toHaveProperty("options");
    questionCopy.questions[0]?.options?.push({ label: "dev" });
    expect(question.questions[0]?.options).toEqual([{ label: "main" }]);
  });
});
