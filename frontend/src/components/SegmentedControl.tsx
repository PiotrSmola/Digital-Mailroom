import type { LucideIcon } from 'lucide-react';
import { useId } from 'react';

export interface SegmentedOption<T extends string> {
  value: T;
  /** Visible text, also the start of the accessible name. */
  label: string;
  /** Extra words for assistive technology only (e.g. the full language name). */
  srDescription?: string;
  /** Language of the option text, when it differs from the page language. */
  lang?: string;
  /** With an icon, the visible text is hidden on narrow screens (still announced). */
  icon?: LucideIcon;
}

interface SegmentedControlProps<T extends string> {
  legend: string;
  options: readonly SegmentedOption<T>[];
  value: T;
  onChange: (value: T) => void;
}

/**
 * A group of mutually exclusive choices built from native radio buttons, so arrow keys,
 * Tab and screen readers behave as users expect. Each segment is at least 44x44 px.
 */
export function SegmentedControl<T extends string>({
  legend,
  options,
  value,
  onChange,
}: SegmentedControlProps<T>) {
  const name = useId();

  return (
    <fieldset className="m-0 min-w-0 border-0 p-0">
      <legend className="sr-only">{legend}</legend>
      {/* p-1.5: the 2px-offset, 2px-wide focus ring sits inside the frame with a 2px strip
          of background left before the frame border. gap-1 keeps segments apart. */}
      <div className="inline-flex gap-1 rounded-md border border-border-strong bg-surface p-1.5">
        {options.map((option) => {
          const Icon = option.icon;
          const checked = option.value === value;
          return (
            <label
              key={option.value}
              lang={option.lang}
              className={[
                'relative inline-flex min-h-11 min-w-11 cursor-pointer items-center justify-center',
                // Only colours transition: a transitioning outline would fade the focus
                // ring in from the text colour.
                'gap-1.5 rounded-sm px-2.5 text-sm font-medium select-none',
                'transition-[background-color,color]',
                'has-focus-visible:outline-2 has-focus-visible:outline-offset-2',
                'has-focus-visible:z-10 has-focus-visible:outline-focus',
                // In forced-colors mode (Windows contrast themes) backgrounds are replaced
                // by system colours, which would hide the selection: paint the checked
                // option with the system Highlight pair instead. That needs
                // forced-color-adjust: none, which would also keep the authored ring
                // colour, so the ring is set to a system colour explicitly.
                checked
                  ? [
                      'bg-accent text-on-accent',
                      'forced-colors:bg-[Highlight] forced-colors:text-[HighlightText]',
                      'forced-colors:forced-color-adjust-none',
                      'forced-colors:has-focus-visible:outline-[CanvasText]',
                    ].join(' ')
                  : 'text-fg-muted hover:bg-surface-muted hover:text-fg',
              ].join(' ')}
            >
              <input
                type="radio"
                name={name}
                value={option.value}
                checked={checked}
                onChange={() => {
                  onChange(option.value);
                }}
                className="sr-only"
              />
              {Icon ? <Icon aria-hidden="true" className="size-4 shrink-0" /> : null}
              <span className={Icon ? 'max-sm:sr-only' : undefined}>{option.label}</span>
              {option.srDescription ? (
                <span className="sr-only">{`, ${option.srDescription}`}</span>
              ) : null}
            </label>
          );
        })}
      </div>
    </fieldset>
  );
}
