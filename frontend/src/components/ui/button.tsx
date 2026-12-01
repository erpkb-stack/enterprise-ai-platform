import { Slot } from "@radix-ui/react-slot";
import { cva, type VariantProps } from "class-variance-authority";
import { LoaderCircle } from "lucide-react";
import type { ButtonHTMLAttributes } from "react";
import { cn } from "@/lib/utils";

const styles = cva(
  "inline-flex select-none items-center justify-center gap-1.5 whitespace-nowrap rounded-lg font-medium transition-colors disabled:opacity-45 [&_svg]:shrink-0",
  {
    variants: {
      variant: {
        primary: "bg-accent text-accent-ink hover:brightness-110",
        secondary: "border border-line-strong bg-panel text-ink hover:bg-hover",
        ghost: "text-ink-2 hover:bg-hover hover:text-ink",
        danger: "text-bad hover:bg-bad-soft",
      },
      size: { md: "h-8.5 px-3.5 text-[13px]", sm: "h-7 px-2.5 text-xs", icon: "size-8" },
    },
    defaultVariants: { variant: "secondary", size: "md" },
  },
);
type Props = ButtonHTMLAttributes<HTMLButtonElement> & VariantProps<typeof styles> & { asChild?: boolean; busy?: boolean };
export function Button({ className, variant, size, asChild, busy, children, disabled, ...p }: Props) {
  const C = asChild ? Slot : "button";
  return (
    <C type={asChild ? undefined : "button"} className={cn(styles({ variant, size }), className)} disabled={disabled || busy} {...p}>
      {asChild ? children : <>{busy && <LoaderCircle className="size-3.5 animate-spin" />}{children}</>}
    </C>
  );
}
