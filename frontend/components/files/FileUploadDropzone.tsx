"use client";

import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { ClipboardPaste, Loader2, UploadCloud } from "lucide-react";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { DOC_TYPE_LABELS, uploadFile } from "@/lib/api/files";
import type { DocType } from "@/lib/api/types";

const ACCEPTED_EXTENSIONS = [
  ".pdf", ".docx", ".pptx", ".xlsx", ".csv", ".txt", ".md", ".jpg", ".jpeg", ".png", ".webp",
];

const HINTS: Record<DocType, string> = {
  notes: "Quizzes and vivas are made from these.",
  syllabus: "Shows what your exam covers. You won't be quizzed on it directly.",
  past_paper: "Optional. Shows your exam's style. You won't be quizzed on it directly.",
};

function timestamp() {
  return new Date().toISOString().slice(0, 19).replace(/[:T]/g, "-");
}

export function FileUploadDropzone() {
  const [docType, setDocType] = useState<DocType>("notes");
  const [isDragOver, setIsDragOver] = useState(false);
  const [progress, setProgress] = useState<string | null>(null);
  const [isPasting, setIsPasting] = useState(false);
  const [pastedText, setPastedText] = useState("");
  const inputRef = useRef<HTMLInputElement>(null);
  const busyRef = useRef(false);
  const queryClient = useQueryClient();

  async function handleFiles(files: File[]): Promise<boolean> {
    if (files.length === 0) return false;
    if (busyRef.current) {
      toast.error("Please wait for the current upload to finish.");
      return false;
    }
    busyRef.current = true;
    let allUploaded = true;

    // One at a time, so photos stay within the AI rate limit.
    for (const [i, file] of files.entries()) {
      const ext = `.${file.name.split(".").pop()?.toLowerCase()}`;
      if (!ACCEPTED_EXTENSIONS.includes(ext)) {
        toast.error(`${file.name}: this file type isn't supported.`);
        allUploaded = false;
        continue;
      }
      setProgress(files.length > 1 ? `Reading file ${i + 1} of ${files.length}...` : "Reading your file...");
      try {
        const result = await uploadFile(file, docType);
        toast.success(result.message);
      } catch (e) {
        allUploaded = false;
        toast.error(`${file.name}: ${e instanceof Error ? e.message : "Upload failed."}`);
      }
      queryClient.invalidateQueries({ queryKey: ["files"] });
    }

    busyRef.current = false;
    setProgress(null);
    return allUploaded;
  }

  async function handlePastedText() {
    const name = `pasted-${docType.replace("_", "-")}-${timestamp()}.txt`;
    if (await handleFiles([new File([pastedText], name, { type: "text/plain" })])) {
      setPastedText("");
      setIsPasting(false);
    }
  }

  // Ctrl+V of a screenshot or copied file anywhere on the page. No dependency list, so
  // the listener always sees the currently selected document type.
  useEffect(() => {
    function onPaste(e: ClipboardEvent) {
      const files = Array.from(e.clipboardData?.files ?? []);
      if (files.length === 0) return;
      e.preventDefault();
      // Screenshots are all called "image.png", so rename them to avoid overwriting each other.
      handleFiles(
        files.map((f, i) =>
          f.name === "image.png" ? new File([f], `pasted-${timestamp()}-${i + 1}.png`, { type: f.type }) : f
        )
      );
    }
    window.addEventListener("paste", onPaste);
    return () => window.removeEventListener("paste", onPaste);
  });

  const isUploading = progress !== null;

  return (
    <div className="flex flex-col gap-4">
      <div className="space-y-2">
        <Label>What are you adding?</Label>
        <Tabs value={docType} onValueChange={(v) => setDocType(v as DocType)}>
          <TabsList className="w-full">
            {(Object.keys(DOC_TYPE_LABELS) as DocType[]).map((t) => (
              <TabsTrigger key={t} value={t} className="flex-1" disabled={isUploading}>
                {DOC_TYPE_LABELS[t]}
              </TabsTrigger>
            ))}
          </TabsList>
        </Tabs>
        <p className="text-xs text-muted-foreground">{HINTS[docType]}</p>
      </div>

      <div
        onClick={() => inputRef.current?.click()}
        onDragOver={(e) => {
          e.preventDefault();
          setIsDragOver(true);
        }}
        onDragLeave={() => setIsDragOver(false)}
        onDrop={(e) => {
          e.preventDefault();
          setIsDragOver(false);
          handleFiles(Array.from(e.dataTransfer.files));
        }}
        className={cn(
          "flex cursor-pointer flex-col items-center justify-center gap-3 rounded-xl border-2 border-dashed px-6 py-12 text-center transition-colors",
          isDragOver ? "border-primary bg-primary/5" : "border-border hover:border-primary/50 hover:bg-muted/40"
        )}
      >
        <input
          ref={inputRef}
          type="file"
          multiple
          accept={ACCEPTED_EXTENSIONS.join(",")}
          hidden
          onClick={(e) => e.stopPropagation()}
          onChange={(e) => {
            const files = Array.from(e.target.files ?? []);
            e.target.value = ""; // allow choosing the same file again
            handleFiles(files);
          }}
        />
        {isUploading ? (
          <Loader2 className="size-8 animate-spin text-primary" />
        ) : (
          <UploadCloud className="size-8 text-muted-foreground" />
        )}
        <div>
          <p className="text-sm font-medium">{progress ?? "Drop files here, click to browse, or paste a screenshot"}</p>
          <p className="mt-1 text-xs text-muted-foreground">
            {isUploading
              ? "Photos and scans can take a minute or more"
              : "PDF, Word, PowerPoint, Excel, CSV, text, JPG, PNG or WebP"}
          </p>
        </div>
      </div>

      {isPasting ? (
        <div className="flex flex-col gap-2">
          <Textarea
            placeholder="Paste your text here..."
            value={pastedText}
            onChange={(e) => setPastedText(e.target.value)}
            className="max-h-64 min-h-32"
            disabled={isUploading}
          />
          <div className="flex justify-end gap-2">
            <Button variant="ghost" size="sm" onClick={() => setIsPasting(false)} disabled={isUploading}>
              Cancel
            </Button>
            <Button size="sm" onClick={handlePastedText} disabled={isUploading || !pastedText.trim()}>
              Add as {DOC_TYPE_LABELS[docType].toLowerCase()}
            </Button>
          </div>
        </div>
      ) : (
        <Button variant="outline" size="sm" className="gap-1.5 self-start" onClick={() => setIsPasting(true)}>
          <ClipboardPaste className="size-4" /> Paste text instead
        </Button>
      )}
    </div>
  );
}
