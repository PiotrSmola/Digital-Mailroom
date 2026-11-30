import { zodResolver } from '@hookform/resolvers/zod';
import { useState } from 'react';
import { useForm } from 'react-hook-form';
import { useTranslation } from 'react-i18next';
import { z } from 'zod';

import { SegmentedControl, type SegmentedOption } from '../../components/SegmentedControl';
import { Button } from '../../components/ui/Button';
import { TextField } from '../../components/ui/Field';
import { MAX_RANGE_DAYS, PRESETS, rangeProblem, type DayRange, type Preset, type RangeSelection } from './range';

type Choice = `${Preset}` | 'custom';

interface RangePickerProps {
  selection: RangeSelection;
  today: string;
  onPreset: (preset: Preset) => void;
  onCustom: (range: DayRange) => void;
}

// Messages are translation keys of the `stats` namespace, translated when shown.
const customSchema = z
  .object({ from: z.string(), to: z.string() })
  .superRefine(({ from, to }, context) => {
    const problem = rangeProblem(from, to);
    if (problem === null) return;
    const path = problem === 'toRequired' || problem === 'tooLong' ? 'to' : 'from';
    context.addIssue({ code: 'custom', path: [path], message: `range.errors.${problem}` });
  });

type CustomForm = z.infer<typeof customSchema>;
type ErrorKey = `range.errors.${NonNullable<ReturnType<typeof rangeProblem>>}`;

/**
 * The period of the whole view: the last 7, 30 or 90 days, or a custom range of days
 * (at most 366, the contract's limit). One row above everything it scopes.
 */
export function RangePicker({ selection, today, onPreset, onCustom }: RangePickerProps) {
  const { t } = useTranslation('stats');
  const [customOpen, setCustomOpen] = useState(selection.kind === 'custom');
  const value: Choice = customOpen || selection.kind === 'custom' ? 'custom' : (String(selection.preset) as Choice);

  const options: SegmentedOption<Choice>[] = [
    ...PRESETS.map((preset) => ({
      value: String(preset) as Choice,
      label: t('range.last', { count: preset }),
      srDescription: t('range.lastLong', { count: preset }),
    })),
    { value: 'custom', label: t('range.custom') },
  ];

  const {
    register,
    handleSubmit,
    formState: { errors },
  } = useForm<CustomForm>({
    resolver: zodResolver(customSchema),
    values: { from: selection.range.from, to: selection.range.to },
    resetOptions: { keepDirtyValues: true },
  });

  const errorText = (message: string | undefined) =>
    message ? t(message as ErrorKey, { max: MAX_RANGE_DAYS }) : undefined;

  return (
    <div className="flex flex-col gap-4">
      <SegmentedControl
        legend={t('range.legend')}
        options={options}
        value={value}
        onChange={(choice) => {
          if (choice === 'custom') {
            setCustomOpen(true);
            return;
          }
          setCustomOpen(false);
          onPreset(Number(choice) as Preset);
        }}
      />
      {value === 'custom' ? (
        <form
          noValidate
          aria-label={t('range.custom')}
          onSubmit={(event) => {
            void handleSubmit(({ from, to }) => {
              onCustom({ from, to });
            })(event);
          }}
          className="flex flex-col gap-3"
        >
          <p className="text-sm text-fg-muted">
            {t('range.customHint', { max: MAX_RANGE_DAYS })}
          </p>
          <div className="flex flex-col gap-3 sm:flex-row sm:items-start">
            <TextField
              type="date"
              label={t('range.from')}
              max={today}
              error={errorText(errors.from?.message)}
              fieldClassName="sm:w-48"
              {...register('from')}
            />
            <TextField
              type="date"
              label={t('range.to')}
              max={today}
              error={errorText(errors.to?.message)}
              fieldClassName="sm:w-48"
              {...register('to')}
            />
            <Button type="submit" variant="primary" className="sm:mt-[1.875rem]">
              {t('range.show')}
            </Button>
          </div>
        </form>
      ) : null}
    </div>
  );
}
