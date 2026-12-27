import type React from "react";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  chatGptOAuthOutcome,
  type ProviderAccountInput,
} from "@opencuria/chat-core/providerAccounts";
import type { OpenCuriaClient } from "@opencuria/client/client";
import { useLatest } from "../../../ui/useLatest";
import { errorMessage } from "@opencuria/client/failures";

export interface ChatGptLogin {
  /** A device code is shown and the server is polled. */
  pending: boolean;
  starting: boolean;
  userCode: string;
  verificationUrl: string;
  error: string | null;
  start: (
    input: Pick<ProviderAccountInput, "label" | "shared"> & {
      account_id?: string;
    },
  ) => Promise<void>;
  cancel: () => void;
}

type LoginState = Omit<ChatGptLogin, "start" | "cancel">;
type SetLoginState = React.Dispatch<React.SetStateAction<LoginState>>;

const IDLE: LoginState = {
  pending: false,
  starting: false,
  userCode: "",
  verificationUrl: "",
  error: null,
};

/** Cancels a flow on the server; a failed cancel leaves it to expire. */
function cancelFlow(client: OpenCuriaClient, id: string): void {
  void client.providerAccounts.cancelChatGptOAuth(id).catch(() => undefined);
}

/**
 * The running flow: its id, the poll timer, and a generation that every
 * stop advances, so that answers for an older flow are dropped.
 */
function useFlow(client: OpenCuriaClient) {
  const flow = useRef<string | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const generation = useRef(0);
  const stop = useCallback(() => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
    const id = flow.current;
    flow.current = null;
    generation.current += 1;
    if (id) cancelFlow(client, id);
  }, [client]);
  const later = useCallback((run: () => void, seconds: number) => {
    timer.current = setTimeout(run, seconds * 1000);
  }, []);
  return { flow, generation, stop, later };
}

type Flow = ReturnType<typeof useFlow>;

/** Polls a flow, one request at a time, until it connects, expires or fails. */
function usePoll(
  client: OpenCuriaClient,
  { flow, generation, later }: Flow,
  setState: SetLoginState,
  onConnected: () => void,
) {
  const connected = useLatest(onConnected);
  const poll = useCallback(
    async (id: string, seconds: number, owner: number): Promise<void> => {
      try {
        const status = await client.providerAccounts.chatGptOAuthStatus(id);
        if (owner !== generation.current) return;
        const outcome = chatGptOAuthOutcome(status.status);
        if (outcome === "pending") {
          later(() => void poll(id, seconds, owner), seconds);
          return;
        }
        flow.current = null;
        setState((current) => ({
          ...current,
          pending: false,
          error: typeof outcome === "object" ? outcome.error : null,
        }));
        if (outcome === "connected") connected()();
      } catch (cause) {
        if (owner !== generation.current) return;
        flow.current = null;
        setState((current) => ({
          ...current,
          pending: false,
          error: errorMessage(cause, "OAuth polling failed"),
        }));
      }
    },
    [client, flow, generation, later, setState, connected],
  );
  return poll;
}

/**
 * ChatGPT device login: shows a code to enter at OpenAI and polls the
 * server, one request at a time, until it connects, expires or is denied.
 * A running flow is cancelled when a new one starts and on unmount.
 */
export function useChatGptLogin(
  client: OpenCuriaClient,
  onConnected: () => void,
): ChatGptLogin {
  const [state, setState] = useState<LoginState>(IDLE);
  const running = useFlow(client);
  const { flow, generation, stop, later } = running;
  const poll = usePoll(client, running, setState, onConnected);

  const start = useCallback<ChatGptLogin["start"]>(
    async (input) => {
      stop();
      const owner = generation.current;
      setState({ ...IDLE, starting: true });
      try {
        const started = await client.providerAccounts.startChatGptOAuth(input);
        if (owner !== generation.current) {
          cancelFlow(client, started.flow_id);
          return;
        }
        if (!started.flow_id)
          throw new Error("OAuth flow could not be scoped to this account.");
        flow.current = started.flow_id;
        const seconds = Math.max(1, started.interval || 5);
        setState({
          ...IDLE,
          pending: true,
          userCode: started.user_code,
          verificationUrl: started.verification_url,
        });
        later(() => void poll(started.flow_id, seconds, owner), seconds);
      } catch (cause) {
        if (owner !== generation.current) return;
        setState((current) => ({
          ...current,
          starting: false,
          error: errorMessage(cause, "Failed to start OAuth"),
        }));
      }
    },
    [client, poll, stop, flow, generation, later],
  );

  const cancel = useCallback(() => {
    stop();
    setState((current) => ({ ...current, pending: false, starting: false }));
  }, [stop]);

  useEffect(() => stop, [stop]);
  return { ...state, start, cancel };
}
