import { useEffect, useState } from "react";
import QRCode from "qrcode";

interface QrCodeSvgProps {
  value: string;
  size?: number;
}

/** Renders the 2FA otpauth URI locally in the browser — never sends secrets over the network. */
export function QrCodeSvg({ value, size = 192 }: QrCodeSvgProps) {
  const [svgMarkup, setSvgMarkup] = useState<string>("");

  useEffect(() => {
    let active = true;
    QRCode.toString(value, { type: "svg", width: size, margin: 1 })
      .then((svg) => {
        if (active) setSvgMarkup(svg);
      })
      .catch(() => {
        if (active) setSvgMarkup("");
      });
    return () => {
      active = false;
    };
  }, [value, size]);

  if (!svgMarkup) {
    return <div className="qr-placeholder">Generating QR code…</div>;
  }

  return (
    <div
      className="qr-box"
      style={{ width: size, height: size }}
      aria-label="Authenticator QR Code"
      dangerouslySetInnerHTML={{ __html: svgMarkup }}
    />
  );
}
