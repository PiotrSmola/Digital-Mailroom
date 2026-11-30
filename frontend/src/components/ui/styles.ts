// Shared class recipes for controls that are not always the same element: a react-router
// <Link> styled as a button, a <label> styled as a button (file input), and so on.
// Components in this folder use them too, so every button and link looks the same.
import { cn } from './cn';

export type ButtonVariant = 'primary' | 'secondary' | 'ghost' | 'danger' | 'dangerSubtle';
export type ButtonSize = 'md' | 'sm';

const BUTTON_BASE = [
  'inline-flex shrink-0 items-center justify-center gap-2 rounded-md border font-medium',
  'whitespace-nowrap select-none no-underline',
  // Only colours transition: a transitioning outline would fade the focus ring in.
  'transition-[background-color,border-color,color]',
  'aria-disabled:cursor-not-allowed aria-disabled:opacity-60',
  'disabled:cursor-not-allowed disabled:opacity-60',
].join(' ');

const BUTTON_SIZES: Record<ButtonSize, string> = {
  // 44 px: the touch target size of the panel (plan, "Responsywność").
  md: 'min-h-11 px-4 text-[0.9375rem]',
  // 36 px: only inside dense desktop tables and toolbars.
  sm: 'min-h-9 px-3 text-sm',
};

// The transparent borders show as button outlines in forced-colours mode, where fills
// are removed.
const BUTTON_VARIANTS: Record<ButtonVariant, string> = {
  primary:
    'border-transparent bg-accent text-on-accent hover:bg-accent-hover hover:text-on-accent forced-colors:border-[ButtonText]',
  secondary: 'border-border-strong bg-surface text-fg hover:bg-surface-muted hover:text-fg',
  ghost: 'border-transparent bg-transparent text-fg hover:bg-surface-muted hover:text-fg',
  danger:
    'border-transparent bg-danger text-on-danger hover:bg-danger-hover hover:text-on-danger forced-colors:border-[ButtonText]',
  dangerSubtle: 'border-danger-border bg-surface text-danger hover:bg-danger-subtle hover:text-danger',
};

export function buttonClasses({
  variant = 'secondary',
  size = 'md',
  className,
}: { variant?: ButtonVariant; size?: ButtonSize; className?: string } = {}): string {
  return cn(BUTTON_BASE, BUTTON_SIZES[size], BUTTON_VARIANTS[variant], className);
}

/**
 * Text links. `-mx-1 px-1` gives the focus ring room beside the text while the text
 * stays aligned with its neighbours; `standalone` links (a link on its own line, e.g.
 * "Back to the inbox") also get the 44 px touch target.
 */
export function linkClasses({
  standalone = false,
  className,
}: { standalone?: boolean; className?: string } = {}): string {
  return cn(
    '-mx-1 rounded-sm px-1 font-medium text-accent underline decoration-1 underline-offset-[3px]',
    'hover:text-accent-hover hover:decoration-2',
    standalone && 'inline-flex min-h-11 items-center gap-2',
    className,
  );
}

/** Text inputs, selects and text areas share one frame. */
export const CONTROL_FRAME = [
  'w-full rounded-md border border-border-strong bg-surface text-base text-fg',
  'placeholder:text-fg-muted',
  // An invalid field gets a 2 px danger frame (inset shadow: no layout shift); the error
  // text below says what is wrong, so colour is not the only signal.
  'aria-invalid:border-danger aria-invalid:shadow-[inset_0_0_0_1px_var(--dm-color-danger)]',
  // Disabled: a dashed frame on the muted fill, so it reads as "not editable" in both
  // themes (in dark mode the muted fill alone is barely different from the surface).
  'disabled:cursor-not-allowed disabled:border-dashed disabled:bg-surface-muted disabled:text-fg-muted',
].join(' ');
