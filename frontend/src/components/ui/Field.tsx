import { ChevronDown, CircleAlert } from 'lucide-react';
import { useId, type ComponentPropsWithRef, type ReactNode } from 'react';

import { cn } from './cn';
import { CONTROL_FRAME } from './styles';

/** What a control needs to be tied to its label, hint and error. */
export interface FieldControlProps {
  id: string;
  'aria-describedby': string | undefined;
  'aria-invalid': true | undefined;
  'aria-required': true | undefined;
}

interface FieldProps {
  label: ReactNode;
  /** Help text under the label, read with the field. */
  hint?: ReactNode;
  /** The error message (already translated). Shown under the control and read with it. */
  error?: ReactNode;
  required?: boolean;
  /** Visually hide the label (it still names the control). */
  hideLabel?: boolean;
  className?: string;
  /** Renders the control with the ids and ARIA attributes it needs. */
  children: (control: FieldControlProps) => ReactNode;
  /** A fixed id for the control (default: generated). */
  id?: string;
}

/**
 * Label + control + hint + error, wired for assistive technology: the label names the
 * control, the hint and the error describe it (`aria-describedby`), and `aria-invalid`
 * marks it while there is an error. The error has an icon, so it is not colour alone.
 */
export function Field({ label, hint, error, required, hideLabel, className, children, id }: FieldProps) {
  const generated = useId();
  const controlId = id ?? `field-${generated}`;
  const hintId = hint ? `${controlId}-hint` : undefined;
  const errorId = error ? `${controlId}-error` : undefined;
  const describedBy = [hintId, errorId].filter(Boolean).join(' ') || undefined;

  return (
    <div className={cn('flex flex-col gap-1.5', className)}>
      <label htmlFor={controlId} className={cn('text-sm font-medium text-fg', hideLabel && 'sr-only')}>
        {label}
      </label>
      {hint ? (
        <p id={hintId} className="text-sm text-fg-muted">
          {hint}
        </p>
      ) : null}
      {children({
        id: controlId,
        'aria-describedby': describedBy,
        'aria-invalid': error ? true : undefined,
        'aria-required': required ? true : undefined,
      })}
      {error ? (
        <p id={errorId} className="flex items-start gap-1.5 text-sm text-danger">
          <CircleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
          <span>{error}</span>
        </p>
      ) : null}
    </div>
  );
}

type FieldOwnProps = Pick<FieldProps, 'label' | 'hint' | 'error' | 'hideLabel' | 'required'> & {
  /** Classes of the wrapper (label, control and messages). */
  fieldClassName?: string;
};

export type InputProps = ComponentPropsWithRef<'input'>;

/** A bare text input in the panel's frame (use TextField for the labelled one). */
export function Input({ className, ...props }: InputProps) {
  return <input className={cn(CONTROL_FRAME, 'min-h-11 px-3', className)} {...props} />;
}

export type TextFieldProps = FieldOwnProps & Omit<InputProps, 'id'> & { id?: string };

/** A labelled text input. Spreads React Hook Form's `register(...)` result. */
export function TextField({ label, hint, error, hideLabel, required, fieldClassName, id, ...props }: TextFieldProps) {
  return (
    <Field label={label} hint={hint} error={error} hideLabel={hideLabel} required={required} className={fieldClassName} id={id}>
      {(control) => <Input {...control} {...props} />}
    </Field>
  );
}

export type TextAreaProps = FieldOwnProps & Omit<ComponentPropsWithRef<'textarea'>, 'id'> & { id?: string };

export function TextAreaField({ label, hint, error, hideLabel, required, fieldClassName, className, id, rows = 4, ...props }: TextAreaProps) {
  return (
    <Field label={label} hint={hint} error={error} hideLabel={hideLabel} required={required} className={fieldClassName} id={id}>
      {(control) => (
        <textarea rows={rows} className={cn(CONTROL_FRAME, 'px-3 py-2.5', className)} {...control} {...props} />
      )}
    </Field>
  );
}

export type SelectProps = ComponentPropsWithRef<'select'>;

/** A native select (keyboard, screen readers and mobile pickers work as expected). */
export function Select({ className, children, ...props }: SelectProps) {
  return (
    <span className="relative flex w-full">
      <select className={cn(CONTROL_FRAME, 'min-h-11 appearance-none pr-10 pl-3', className)} {...props}>
        {children}
      </select>
      <ChevronDown aria-hidden="true" className="pointer-events-none absolute top-1/2 right-3 size-4 -translate-y-1/2 text-fg-muted" />
    </span>
  );
}

export type SelectFieldProps = FieldOwnProps & Omit<SelectProps, 'id'> & { id?: string };

export function SelectField({ label, hint, error, hideLabel, required, fieldClassName, id, children, ...props }: SelectFieldProps) {
  return (
    <Field label={label} hint={hint} error={error} hideLabel={hideLabel} required={required} className={fieldClassName} id={id}>
      {(control) => (
        <Select {...control} {...props}>
          {children}
        </Select>
      )}
    </Field>
  );
}

export type CheckboxProps = Omit<ComponentPropsWithRef<'input'>, 'type' | 'id'> & {
  label: ReactNode;
  hint?: ReactNode;
  error?: ReactNode;
  id?: string;
};

/** A native checkbox with its label as a 44 px row. */
export function Checkbox({ label, hint, error, id, className, ...props }: CheckboxProps) {
  const generated = useId();
  const controlId = id ?? `checkbox-${generated}`;
  const hintId = hint ? `${controlId}-hint` : undefined;
  const errorId = error ? `${controlId}-error` : undefined;
  return (
    <div className={cn('flex flex-col gap-1', className)}>
      <label htmlFor={controlId} className="flex min-h-11 cursor-pointer items-center gap-3 text-fg">
        <input
          id={controlId}
          type="checkbox"
          aria-describedby={[hintId, errorId].filter(Boolean).join(' ') || undefined}
          aria-invalid={error ? true : undefined}
          className="size-5 shrink-0 cursor-pointer accent-accent"
          {...props}
        />
        <span>{label}</span>
      </label>
      {hint ? (
        <p id={hintId} className="pl-8 text-sm text-fg-muted">
          {hint}
        </p>
      ) : null}
      {error ? (
        <p id={errorId} className="flex items-start gap-1.5 pl-8 text-sm text-danger">
          <CircleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
          <span>{error}</span>
        </p>
      ) : null}
    </div>
  );
}
