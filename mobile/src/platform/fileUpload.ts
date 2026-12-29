import { UploadType, type File } from "expo-file-system";
import type { OpenCuriaClient } from "@opencuria/client/client";
import {
  FileTransferError,
  type WorkspaceFileUploadInput,
} from "@opencuria/client/files";

/** The client's part that uploads a file whose bytes the app sends itself. */
export interface UploadClient {
  files: Pick<OpenCuriaClient["files"], "uploadWith">;
}

/** Where the bytes go, and what ends the transfer early. */
interface UploadTarget extends Omit<WorkspaceFileUploadInput, "size"> {
  signal?: AbortSignal;
}

/**
 * Stream a file of this device into a workspace and return its path there. An
 * interrupted transfer starts again by itself, e.g. after the app was in the
 * background; a file that is gone by then ends it.
 */
export async function uploadFile(
  client: UploadClient,
  workspaceId: string,
  file: File,
  { signal, ...target }: UploadTarget,
): Promise<string> {
  const { path } = await client.files.uploadWith(
    workspaceId,
    { ...target, size: file.size },
    async (url) => {
      if (!file.exists)
        throw new FileTransferError(
          `Could not read ${target.filename}.`,
          "file_unavailable",
        );
      return file.upload(url, {
        httpMethod: "PUT",
        uploadType: UploadType.BINARY_CONTENT,
        headers: { "Content-Type": "application/octet-stream" },
        ...(signal ? { signal } : {}),
      });
    },
    signal,
  );
  return path;
}
