import { zodResolver } from '@hookform/resolvers/zod';
import { useMutation } from '@tanstack/react-query';
import { LogIn } from 'lucide-react';
import { useForm } from 'react-hook-form';
import { useTranslation } from 'react-i18next';
import { Navigate, useSearchParams } from 'react-router';
import { z } from 'zod';

import { login } from '../../api/auth';
import type { LoginRequest } from '../../api/types';
import { safeReturnPath, useSession } from '../../auth/session';
import { BrandMark } from '../../components/BrandMark';
import { DisplaySettings } from '../../components/DisplaySettings';
import { MAIN_CONTENT_ID } from '../../components/layout';
import { PageHeading } from '../../components/PageHeading';
import { Button } from '../../components/ui/Button';
import { TextField } from '../../components/ui/Field';
import { Notice } from '../../components/ui/Notice';
import { errorMessage } from '../../lib/codes';
import { useDocumentTitle } from '../../lib/useDocumentTitle';
import { mockAccountHint } from '@mocks/start';

const EMAIL_MAX = 320;
const PASSWORD_MAX = 256;

// Messages are translation keys (common namespace), translated when shown, so a language
// switch also translates errors already on screen.
const loginSchema = z.object({
  email: z
    .string()
    .trim()
    .min(1, 'validation.emailRequired')
    .max(EMAIL_MAX, 'validation.tooLong')
    .pipe(z.email('validation.emailInvalid')),
  password: z.string().min(1, 'validation.passwordRequired').max(PASSWORD_MAX, 'validation.tooLong'),
});

type LoginForm = z.infer<typeof loginSchema>;

type ValidationKey = 'validation.emailRequired' | 'validation.emailInvalid' | 'validation.passwordRequired' | 'validation.tooLong';

export function LoginPage() {
  const { t } = useTranslation();
  const session = useSession();
  const [params] = useSearchParams();
  const next = safeReturnPath(params.get('next'));
  useDocumentTitle(t('auth.title'));

  const {
    register,
    handleSubmit,
    formState: { errors },
  } = useForm<LoginForm>({
    resolver: zodResolver(loginSchema),
    defaultValues: { email: '', password: '' },
  });

  const mutation = useMutation({
    mutationFn: (credentials: LoginRequest) => login(credentials),
    // The session turns authenticated and the <Navigate> below takes the user on: one
    // navigation, not two.
    onSuccess: (user) => {
      session.signIn(user);
    },
  });

  if (session.status === 'authenticated') return <Navigate to={next} replace />;

  const fieldError = (name: keyof LoginForm, max: number): string | undefined => {
    const message = errors[name]?.message;
    return message ? t(message as ValidationKey, { max }) : undefined;
  };

  // invalid_credentials: "Wrong e-mail or password" (never which one).
  const submitError = mutation.error ? errorMessage(mutation.error) : null;

  return (
    <div className="flex min-h-dvh flex-col">
      <main id={MAIN_CONTENT_ID} tabIndex={-1} className="flex flex-1 justify-center px-4 py-10 focus:outline-none sm:items-center sm:py-16">
        <div className="flex w-full max-w-[26rem] flex-col gap-6">
          <BrandMark />

          <section aria-labelledby="login-heading" className="flex flex-col gap-5 rounded-lg border border-border bg-surface p-6 sm:p-8">
            <div className="flex flex-col gap-1.5">
              <PageHeading id="login-heading">{t('auth.title')}</PageHeading>
              <p className="text-fg-muted">{t('auth.intro')}</p>
            </div>

            {session.reason === 'expired' ? (
              <Notice tone="warning" role="status">
                {t('auth.expired')}
              </Notice>
            ) : session.reason === 'signedOut' ? (
              <Notice tone="success" role="status">
                {t('auth.signedOut')}
              </Notice>
            ) : null}

            {/* Always rendered, so the alert is announced when its text appears. */}
            <div role="alert" className="empty:hidden">
              {submitError ? <Notice tone="danger">{submitError}</Notice> : null}
            </div>

            <form
              noValidate
              className="flex flex-col gap-4"
              onSubmit={(event) => {
                void handleSubmit((values) => {
                  mutation.mutate({ email: values.email, password: values.password });
                })(event);
              }}
            >
              <TextField
                label={t('auth.email')}
                type="email"
                inputMode="email"
                autoComplete="username"
                spellCheck={false}
                required
                error={fieldError('email', EMAIL_MAX)}
                {...register('email')}
              />
              <TextField
                label={t('auth.password')}
                type="password"
                autoComplete="current-password"
                required
                error={fieldError('password', PASSWORD_MAX)}
                {...register('password')}
              />
              <Button type="submit" variant="primary" icon={LogIn} loading={mutation.isPending} className="mt-2 w-full">
                {mutation.isPending ? t('auth.submitting') : t('auth.submit')}
              </Button>
            </form>
          </section>

          {/* Only with the mock API (VITE_API_MOCKS=1): which demo accounts exist. */}
          {mockAccountHint ? (
            <Notice tone="info" title={t('auth.mockTitle')}>
              {t('auth.mockBody', {
                admin: mockAccountHint.admin,
                reviewer: mockAccountHint.reviewer,
                password: mockAccountHint.password,
              })}
            </Notice>
          ) : null}

          <DisplaySettings className="justify-center" />
        </div>
      </main>
    </div>
  );
}
