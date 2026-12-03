import { useRef, useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { ImagePlus, Sparkles, X } from "lucide-react";
import { api, result } from "../api/runtime";
import { Button, ErrorNotice, Field } from "./ui";

export type DraftForm = "accounts" | "contact" | "invoice" | "bill";
type Picture = {
  name: string;
  media: "image/jpeg" | "image/png";
  data: string;
};

const LONGEST_SIDE = 1800;

/** Shrink a picture in the browser so it uploads quickly and stays under the size limit. */
export async function readPicture(file: File): Promise<Picture> {
  const url = URL.createObjectURL(file);
  try {
    const image = await new Promise<HTMLImageElement>((resolve, reject) => {
      const element = new Image();
      element.onload = () => resolve(element);
      element.onerror = () =>
        reject(new Error("That file is not a picture we can read."));
      element.src = url;
    });
    const scale = Math.min(
      1,
      LONGEST_SIDE / Math.max(image.width, image.height),
    );
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(image.width * scale));
    canvas.height = Math.max(1, Math.round(image.height * scale));
    const context = canvas.getContext("2d");
    if (!context) throw new Error("This browser cannot prepare the picture.");
    context.fillStyle = "#ffffff";
    context.fillRect(0, 0, canvas.width, canvas.height);
    context.drawImage(image, 0, 0, canvas.width, canvas.height);
    let data = canvas.toDataURL("image/jpeg", 0.85).split(",", 2)[1];
    if (data.length > 4_800_000) {
      data = canvas.toDataURL("image/jpeg", 0.72).split(",", 2)[1];
    }
    return { name: file.name, media: "image/jpeg", data };
  } finally {
    URL.revokeObjectURL(url);
  }
}

/**
 * Lets someone describe a record, or add a picture of it, and have the AI fill in the
 * form. Nothing is saved here: the draft goes back to the form for review.
 */
export function AiDraftPanel({
  businessId,
  form,
  placeholder,
  onDraft,
  open = false,
}: {
  businessId: string;
  form: DraftForm;
  placeholder: string;
  onDraft: (draft: Record<string, unknown>, notes: string[]) => void;
  open?: boolean;
}) {
  const [instruction, setInstruction] = useState("");
  const [picture, setPicture] = useState<Picture>();
  const [pictureError, setPictureError] = useState<unknown>();
  const [notes, setNotes] = useState<string[]>();
  const fileInput = useRef<HTMLInputElement>(null);
  const draft = useMutation({
    mutationFn: () =>
      result(
        api.POST("/api/v1/businesses/{business_id}/ai/form-drafts", {
          params: { path: { business_id: businessId } },
          body: {
            form,
            instruction: instruction.trim(),
            image_base64: picture?.data ?? null,
            media_type: picture?.media ?? null,
          },
        }),
      ),
    onSuccess: (answer) => {
      setNotes(answer.notes);
      onDraft(answer.draft as Record<string, unknown>, answer.notes);
    },
  });
  return (
    <details className="ai-draft" open={open}>
      <summary>
        <Sparkles size={16} aria-hidden="true" />
        Fill in with AI
      </summary>
      <p className="muted">
        Describe it in a sentence, or add a screenshot or photo. The AI fills in
        the form; nothing is saved until you check it and confirm.
      </p>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          event.stopPropagation();
          if (!instruction.trim() && !picture) return;
          setNotes(undefined);
          draft.mutate();
        }}
      >
        <ErrorNotice error={draft.error || pictureError} />
        <Field label="What should the AI fill in?">
          <textarea
            value={instruction}
            maxLength={4000}
            rows={3}
            placeholder={placeholder}
            onChange={(event) => setInstruction(event.target.value)}
          />
        </Field>
        <div className="ai-draft-actions">
          <input
            ref={fileInput}
            type="file"
            accept="image/png,image/jpeg,image/webp"
            hidden
            aria-label="Picture for the AI to read"
            onChange={async (event) => {
              const file = event.target.files?.[0];
              event.target.value = "";
              if (!file) return;
              setPictureError(undefined);
              try {
                setPicture(await readPicture(file));
              } catch (error) {
                setPicture(undefined);
                setPictureError(error);
              }
            }}
          />
          {picture ? (
            <span className="ai-draft-picture">
              <ImagePlus size={16} aria-hidden="true" />
              {picture.name}
              <button
                type="button"
                className="icon-button"
                aria-label={`Remove ${picture.name}`}
                onClick={() => setPicture(undefined)}
              >
                <X size={14} />
              </button>
            </span>
          ) : (
            <Button
              type="button"
              variant="secondary"
              onClick={() => fileInput.current?.click()}
            >
              <ImagePlus size={16} />
              Add a picture
            </Button>
          )}
          <Button
            type="submit"
            busy={draft.isPending}
            disabled={!instruction.trim() && !picture}
          >
            <Sparkles size={16} />
            {draft.isPending ? "Drafting…" : "Draft with AI"}
          </Button>
        </div>
      </form>
      {notes && (
        <div className="notice" role="status">
          <strong>Draft ready. Check every field before you confirm.</strong>
          {notes.length > 0 && (
            <ul>
              {notes.map((note) => (
                <li key={note}>{note}</li>
              ))}
            </ul>
          )}
        </div>
      )}
    </details>
  );
}
