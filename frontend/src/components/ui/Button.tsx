import { LoaderCircle, type LucideIcon } from 'lucide-react';
import type { ComponentPropsWithRef, MouseEvent } from 'react';

import { buttonClasses, type ButtonSize, type ButtonVariant } from './styles';

export interface ButtonProps extends ComponentPropsWithRef<'button'> {
  variant?: ButtonVariant;
  size?: ButtonSize;
  /** An icon before the label (decorative; the label names the button). */
  icon?: LucideIcon;
  /**
   * The action is running: a spinner replaces the icon, clicks are ignored and
   * `aria-disabled` is set. The button stays focusable (a disabled button would drop the
   * keyboard focus to the page).
   */
  loading?: boolean;
}

export function Button({
  variant = 'secondary',
  size = 'md',
  icon: Icon,
  loading = false,
  type = 'button',
  className,
  children,
  onClick,
  ...props
}: ButtonProps) {
  const handleClick = (event: MouseEvent<HTMLButtonElement>) => {
    if (loading) {
      event.preventDefault();
      return;
    }
    onClick?.(event);
  };

  return (
    <button
      type={type}
      className={buttonClasses({ variant, size, className })}
      aria-disabled={loading || undefined}
      aria-busy={loading || undefined}
      onClick={handleClick}
      {...props}
    >
      {loading ? (
        <LoaderCircle aria-hidden="true" className="size-4 shrink-0 animate-spin" />
      ) : Icon ? (
        <Icon aria-hidden="true" className="size-4 shrink-0" />
      ) : null}
      {children}
    </button>
  );
}
