import { useState, type ChangeEvent } from "react";
import { useMutation } from "@tanstack/react-query";
import { UploadCloud, CheckCircle2 } from "lucide-react";
import { api, result } from "../api/runtime";
import { Button, ErrorNotice, Field } from "../components/ui";

function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const value = typeof reader.result === "string" ? reader.result : "";
      const idx = value.indexOf(",");
      resolve(idx >= 0 ? value.slice(idx + 1) : value);
    };
    reader.onerror = () => reject(new Error("Could not read selected file."));
    reader.readAsDataURL(file);
  });
}

export function PublicReceiptUpload({ token }: { token: string }) {
  const [file, setFile] = useState<File | null>(null);
  const [vendor, setVendor] = useState("");
  const [amount, setAmount] = useState("");
  const [doneMessage, setDoneMessage] = useState<string | null>(null);

  const uploadMut = useMutation({
    mutationFn: async () => {
      if (!file) throw new Error("Choose a receipt file before uploading.");
      const b64 = await fileToBase64(file);
      return (await result(
        api.POST("/api/v1/public-uploads/{token}", {
          params: { path: { token } },
          body: {
            filename: file.name,
            file_content_b64: b64,
            extracted_vendor: vendor.trim(),
            extracted_amount: amount.trim() || "0.00",
            expected_vendor: "",
            expected_amount: "0.00",
          },
        }),
      )) as {
        status: string;
        filename: string;
      };
    },
    onSuccess: (data) => {
      setDoneMessage(
        `Received "${data.filename}" (${data.status}). Your accounting team has it on file and this link is now closed.`,
      );
      setFile(null);
    },
  });

  const handleFile = (e: ChangeEvent<HTMLInputElement>) => {
    const chosen = e.target.files?.[0] ?? null;
    setFile(chosen);
  };

  return (
    <main
      className="auth-shell"
      style={{ maxWidth: "520px", margin: "48px auto", padding: "0 16px" }}
    >
      <section className="panel panel-pad stack">
        <h1>Upload requested receipt</h1>
        <p className="muted">
          Attach the PDF, PNG, JPEG, or HEIC receipt requested by your finance
          team. No account sign-in is required; this one-time link closes once
          submitted.
        </p>

        {doneMessage ? (
          <div className="stack" role="status">
            <p className="success-text" style={{ display: "flex", gap: "8px" }}>
              <CheckCircle2 size={18} />
              <span>{doneMessage}</span>
            </p>
          </div>
        ) : (
          <>
            <Field label="Receipt file (PDF, PNG, JPEG, or HEIC)">
              <input
                type="file"
                accept=".pdf,.png,.jpg,.jpeg,.heic"
                onChange={handleFile}
              />
            </Field>
            <div className="form-grid">
              <Field label="Vendor name (optional)">
                <input
                  type="text"
                  value={vendor}
                  onChange={(e) => setVendor(e.target.value)}
                  placeholder="e.g. FedEx"
                />
              </Field>
              <Field label="Receipt total (optional)">
                <input
                  type="text"
                  value={amount}
                  onChange={(e) => setAmount(e.target.value)}
                  placeholder="0.00"
                />
              </Field>
            </div>
            <ErrorNotice error={uploadMut.error} />
            <div className="actions">
              <Button
                type="button"
                busy={uploadMut.isPending}
                disabled={!file}
                onClick={() => uploadMut.mutate()}
              >
                <UploadCloud size={16} />
                Upload receipt
              </Button>
            </div>
          </>
        )}
      </section>
    </main>
  );
}
