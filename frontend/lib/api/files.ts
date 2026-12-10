import { apiDelete, apiGet, apiPatch, apiPostForm } from "./client";
import type { DocType, FileEntry } from "./types";

export interface UploadResult {
  status: string;
  filename: string;
  chunks: number;
  message: string;
}

export const DOC_TYPE_LABELS: Record<DocType, string> = {
  notes: "Study notes",
  syllabus: "Syllabus",
  past_paper: "Past paper",
};

export function getFiles(): Promise<FileEntry[]> {
  return apiGet<FileEntry[]>("/files");
}

export function uploadFile(file: File, docType: DocType): Promise<UploadResult> {
  const formData = new FormData();
  formData.append("file", file);
  formData.append("doc_type", docType);
  return apiPostForm<UploadResult>("/upload", formData);
}

export function setFileType(filename: string, docType: DocType): Promise<{ status: string }> {
  return apiPatch(`/files/${encodeURIComponent(filename)}`, { doc_type: docType });
}

export function deleteFile(filename: string): Promise<{ status: string; message: string }> {
  return apiDelete(`/files/${encodeURIComponent(filename)}`);
}
