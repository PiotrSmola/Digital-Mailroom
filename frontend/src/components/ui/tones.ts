// Tone and icon of every status-like code. Colour is never the only signal: each code
// has its own icon and its translated label next to it (StatusBadge, FieldStateBadge).
import {
  Ban,
  CircleCheck,
  CircleHelp,
  CircleX,
  Eye,
  FileInput,
  FileSearch,
  PackageCheck,
  Scale,
  ScanText,
  Tags,
  TriangleAlert,
  type LucideIcon,
} from 'lucide-react';

import type { DocumentStatus, FieldState } from '../../api/enums';

export type Tone = 'neutral' | 'progress' | 'warning' | 'success' | 'danger' | 'info';

/** Text, background and border classes of a tone (tokens in styles/tokens.css). */
export const TONE_CLASSES: Record<Tone, string> = {
  neutral: 'border-neutral-border bg-neutral-subtle text-neutral',
  progress: 'border-progress-border bg-progress-subtle text-progress',
  warning: 'border-warning-border bg-warning-subtle text-warning',
  success: 'border-success-border bg-success-subtle text-success',
  danger: 'border-danger-border bg-danger-subtle text-danger',
  info: 'border-info-border bg-info-subtle text-info',
};

/** Only the foreground colour of a tone (icons and text on a plain surface). */
export const TONE_TEXT: Record<Tone, string> = {
  neutral: 'text-neutral',
  progress: 'text-progress',
  warning: 'text-warning',
  success: 'text-success',
  danger: 'text-danger',
  info: 'text-info',
};

export const STATUS_STYLE: Record<DocumentStatus, { tone: Tone; icon: LucideIcon }> = {
  RECEIVED: { tone: 'neutral', icon: FileInput },
  TEXT_READY: { tone: 'progress', icon: ScanText },
  CLASSIFIED: { tone: 'progress', icon: Tags },
  EXTRACTED: { tone: 'progress', icon: FileSearch },
  NEEDS_REVIEW: { tone: 'warning', icon: Eye },
  APPROVED: { tone: 'success', icon: CircleCheck },
  REJECTED: { tone: 'neutral', icon: Ban },
  EXPORTED: { tone: 'success', icon: PackageCheck },
  FAILED: { tone: 'danger', icon: TriangleAlert },
};

export const FIELD_STATE_STYLE: Record<FieldState, { tone: Tone; icon: LucideIcon }> = {
  confirmed: { tone: 'success', icon: CircleCheck },
  uncertain: { tone: 'warning', icon: CircleHelp },
  rule_failed: { tone: 'danger', icon: CircleX },
  model_judgement: { tone: 'progress', icon: Scale },
};
