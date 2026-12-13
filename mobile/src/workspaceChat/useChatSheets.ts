import { useCallback, useState } from "react";
import { KeyboardController } from "react-native-keyboard-controller";

interface SheetInput {
  /** Changes with the account, workspace or chat; the file viewer closes. */
  contextKey: string;
  offline: boolean;
  /** Sheets that stay open offline; every other sheet closes. */
  offlineSheets: ReadonlySet<string> | undefined;
  setError: (error: string | null) => void;
}

/**
 * The open sheet, the file it shows and the status notices over the chat.
 * Another chat closes the file viewer; going offline or online shows the
 * offline notice again, clears the error and (offline) closes the sheets
 * that need a connection.
 */
export function useChatSheets({
  contextKey,
  offline,
  offlineSheets,
  setError,
}: SheetInput) {
  const [sheet, setSheet] = useState<string | null>(null);
  const [file, setFile] = useState<string | null>(null);
  const [offlineNoticeHidden, setOfflineNoticeHidden] = useState(false);
  const [noticeInset, setNoticeInset] = useState(0);
  const [shownContext, setShownContext] = useState(contextKey);
  const [shownOffline, setShownOffline] = useState(offline);
  if (shownContext !== contextKey) {
    setShownContext(contextKey);
    setFile(null);
    setSheet((current) => (current === "file" ? null : current));
  }
  if (shownOffline !== offline) {
    setShownOffline(offline);
    setOfflineNoticeHidden(false);
    setError(null);
    if (offline) {
      setFile(null);
      setSheet((current) =>
        current && !offlineSheets?.has(current) ? null : current,
      );
    }
  }

  /** Sheets cover the chat, so the keyboard closes before one opens. */
  const openSheet = useCallback((name: string) => {
    void KeyboardController.dismiss().catch(() => undefined);
    setSheet(name);
  }, []);
  const closeSheet = useCallback((name: string) => {
    setSheet((current) => (current === name ? null : current));
  }, []);
  const openFile = (target: string) => {
    setFile(target);
    openSheet("file");
  };
  const closeFile = () => {
    setSheet(null);
    setFile(null);
  };

  return {
    sheet,
    setSheet,
    openSheet,
    closeSheet,
    file,
    setFile,
    openFile,
    closeFile,
    offlineNoticeHidden,
    setOfflineNoticeHidden,
    noticeInset,
    setNoticeInset,
  };
}
