import type { UploadedFile } from "@/types";

const PROFILE = [".pdf", ".docx", ".txt", ".csv", ".xlsx"];
export const EXTENSIONS = { profile: PROFILE, domain: [...PROFILE, ".json"] };
export type DocumentKind = keyof typeof EXTENSIONS;
export const UNSUPPORTED_DOCUMENT =
  "Unsupported document format. Choose PDF, DOCX, TXT, CSV or XLSX. " +
  "JSON is for domain documents only.";

export function supportedUpload({ name }: UploadedFile, kind: DocumentKind): boolean {
  const dot = name.lastIndexOf(".");
  return dot > 0 && EXTENSIONS[kind].includes(name.slice(dot).toLowerCase());
}
