// Loading, empty and error states. Every view designs all three (plan, "Widoki"); these
// give them one look.
import { Inbox, RotateCw, TriangleAlert, type LucideIcon } from 'lucide-react';
import type { ReactNode } from 'react';
import { useTranslation } from 'react-i18next';

import { errorMessage } from '../../lib/codes';
import { Button } from './Button';
import { cn } from './cn';

/** A grey placeholder block in the shape of content that is loading. Decorative. */
export function Skeleton({ className }: { className?: string }) {
  return <span aria-hidden="true" className={cn('block animate-pulse rounded-md bg-skeleton', className)} />;
}

interface LoadingStateProps {
  /** What is loading, for screen readers (default: "Loading…"). */
  label?: string;
  /** Skeleton shapes of the content; default: three text lines. */
  children?: ReactNode;
  className?: string;
}

/** A polite "loading" status around skeleton placeholders. */
export function LoadingState({ label, children, className }: LoadingStateProps) {
  const { t } = useTranslation();
  return (
    <div role="status" aria-live="polite" className={cn('flex flex-col gap-3', className)}>
      <span className="sr-only">{label ?? t('states.loading')}</span>
      {children ?? (
        <>
          <Skeleton className="h-5 w-2/3" />
          <Skeleton className="h-5 w-full" />
          <Skeleton className="h-5 w-5/6" />
        </>
      )}
    </div>
  );
}

type HeadingLevel = 2 | 3;

interface EmptyStateProps {
  title: string;
  body?: ReactNode;
  icon?: LucideIcon;
  /** Usually one button or link that gets the user going. */
  action?: ReactNode;
  headingLevel?: HeadingLevel;
  className?: string;
}

/** Nothing to show yet: what this place is for and how to fill it. */
export function EmptyState({ title, body, icon: Icon = Inbox, action, headingLevel = 2, className }: EmptyStateProps) {
  const Heading = headingLevel === 2 ? 'h2' : 'h3';
  return (
    <div className={cn('rounded-lg border border-border bg-surface px-6 py-12 text-center sm:py-16', className)}>
      <div className="mx-auto mb-4 grid size-12 place-items-center rounded-full border border-border bg-surface-muted text-fg-muted">
        <Icon aria-hidden="true" className="size-6" />
      </div>
      <Heading className="text-lg font-semibold text-fg">{title}</Heading>
      {body ? <div className="mx-auto mt-1 max-w-prose text-fg-muted">{body}</div> : null}
      {action ? <div className="mt-5 flex justify-center">{action}</div> : null}
    </div>
  );
}

interface ErrorStateProps {
  /** The failure (an ApiError is translated by its code; anything else gets a generic text). */
  error: unknown;
  /** Shown as the heading; default "The data could not be loaded". */
  title?: string;
  /** Offers "Try again" when given. */
  onRetry?: () => void;
  /** The retry is running (the button shows it). */
  retrying?: boolean;
  headingLevel?: HeadingLevel;
  className?: string;
}

/**
 * A failed load with the reason and a way out. Not a live region: it replaces content
 * the user asked for, and the heading says what happened.
 */
export function ErrorState({ error, title, onRetry, retrying = false, headingLevel = 2, className }: ErrorStateProps) {
  const { t } = useTranslation();
  const Heading = headingLevel === 2 ? 'h2' : 'h3';
  return (
    <div className={cn('flex flex-col items-start gap-3 rounded-lg border border-danger-border bg-surface p-6', className)}>
      <div className="flex items-start gap-3">
        <TriangleAlert aria-hidden="true" className="mt-0.5 size-5 shrink-0 text-danger" />
        <div className="flex flex-col gap-1">
          <Heading className="font-semibold text-fg">{title ?? t('states.loadFailed')}</Heading>
          <p className="text-fg-muted">{errorMessage(error)}</p>
        </div>
      </div>
      {onRetry ? (
        <Button icon={RotateCw} loading={retrying} onClick={onRetry} className="ml-8">
          {t('actions.retry')}
        </Button>
      ) : null}
    </div>
  );
}
