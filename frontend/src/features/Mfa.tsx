import { Download } from "lucide-react";
import { QRCodeSVG } from "qrcode.react";
import { Button, Code, Field, Input } from "@/components/ui";

export const CodeInput = ({ value, onChange, recovery, label, autoFocus = true }: { label?: string; value: string; onChange: (v: string) => void; recovery?: boolean; autoFocus?: boolean }) => (
  <Field label={label ?? (recovery ? "Recovery code" : "Six-digit code")}>
    <Input autoFocus={autoFocus} required value={value} inputMode={recovery ? "text" : "numeric"} autoComplete="one-time-code" maxLength={recovery ? 24 : 6} className="h-10 font-mono tracking-[0.2em]" onChange={(e) => onChange(recovery ? e.target.value : e.target.value.replace(/\D/g, ""))} />
  </Field>
);
export function ScanSecret({ secret, uri }: { secret: string; uri: string }) {
  return (
    <div className="space-y-3">
      <div className="w-fit rounded-xl bg-white p-3"><QRCodeSVG value={uri} size={168} title="Scan with an authenticator app" /></div>
      <details className="text-xs text-ink-3"><summary className="cursor-pointer">Enter the key by hand</summary><Code className="mt-2 break-all">{secret.match(/.{1,4}/g)?.join(" ")}</Code></details>
    </div>
  );
}
export function RecoveryCodes({ codes }: { codes: string[] }) {
  const save = () => {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([`EIAOP recovery codes. Each works once.\n\n${codes.join("\n")}\n`], { type: "text/plain" }));
    a.download = "eiaop-recovery-codes.txt";
    a.click();
    URL.revokeObjectURL(a.href);
  };
  return (
    <div className="space-y-3">
      <p className="text-ink-2">Keep these somewhere safe. Each one signs you in once if you lose your phone, and they are not shown again.</p>
      <Code className="grid grid-cols-1 gap-1 sm:grid-cols-2">{codes.map((c) => <span key={c}>{c}</span>)}</Code>
      <Button onClick={save}><Download className="size-4" />Download</Button>
    </div>
  );
}
