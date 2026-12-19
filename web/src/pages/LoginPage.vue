<script setup lang="ts">
import { isParsedApiError, type ParsedApiError } from '@/api/error';
import LoadingButton from '@/components/app/LoadingButton.vue';
import SettingsAlert from '@/components/settings/SettingsAlert.vue';
import FieldInput from '@/components/forms/FieldInput.vue';
import { Button } from '@/components/ui/button';
import { useAuth } from '@/composables/useAuth';
import { APP_NAME } from '@/config/app';
import { ArrowRight, Mail } from 'lucide-vue-next';
import { computed, ref } from 'vue';
import { useRoute, useRouter } from 'vue-router';

type LoginStep = 'email' | 'password' | 'setup';

const { lookupEmail, setupPassword, login } = useAuth();
const router = useRouter();
const route = useRoute();

const rawRedirect = computed(() => (route.query.redirect as string) ?? '');
const redirect = computed(() =>
  rawRedirect.value.startsWith('/') && !rawRedirect.value.startsWith('//')
    ? rawRedirect.value
    : '/dashboard',
);

const step = ref<LoginStep>('email');
const email = ref('');
const password = ref('');
const passwordConfirm = ref('');
const isSubmitting = ref(false);
const error = ref<string | ParsedApiError | null>(null);
const setupSuccessMessage = ref<string | null>(null);

const stepTitle = computed(() => {
  if (step.value === 'email') return '用户登录';
  if (step.value === 'setup') return '设置登录密码';
  return '输入密码';
});

const submitLabel = computed(() => {
  if (step.value === 'email') return '继续';
  if (step.value === 'setup') return '设置密码';
  return '登录';
});

const loadingText = computed(() => {
  if (step.value === 'email') return '正在验证...';
  if (step.value === 'setup') return '正在设置...';
  return '正在登录...';
});

function resetToEmailStep() {
  step.value = 'email';
  password.value = '';
  passwordConfirm.value = '';
}

async function handleSubmit(e: Event) {
  e.preventDefault();
  error.value = null;
  setupSuccessMessage.value = null;
  isSubmitting.value = true;

  try {
    const trimmedEmail = email.value.trim();
    if (!trimmedEmail) {
      error.value = '请输入邮箱';
      return;
    }

    if (step.value === 'email') {
      const lookup = await lookupEmail(trimmedEmail);
      if (!lookup.success) {
        error.value = lookup.error?.message ?? '邮箱验证失败';
        return;
      }
      email.value = trimmedEmail;
      step.value = lookup.needsPasswordSetup ? 'setup' : 'password';
      return;
    }

    if (step.value === 'setup') {
      if (!password.value || !passwordConfirm.value) {
        error.value = '请填写并确认密码';
        return;
      }
      const result = await setupPassword(trimmedEmail, password.value, passwordConfirm.value);
      if (!result.success) {
        error.value = result.error?.message ?? '设置密码失败';
        return;
      }
      setupSuccessMessage.value = '密码已设置，请使用邮箱和新密码重新登录';
      resetToEmailStep();
      return;
    }

    const result = await login(trimmedEmail, password.value);
    if (result.success) {
      await router.replace(redirect.value);
    } else {
      error.value = result.error?.message ?? '登录失败';
    }
  } finally {
    isSubmitting.value = false;
  }
}

</script>

<template>
  <main class="login-page relative isolate flex min-h-dvh items-end justify-center px-4 pt-12 pb-[max(6dvh,1.5rem)] md:items-center md:justify-end md:px-[clamp(2rem,8vw,11rem)] md:py-10">
    <div
      class="login-scene pointer-events-none fixed inset-0 -z-10 overflow-hidden"
      aria-hidden="true"
      inert
    >
      <iframe
        src="https://ahri.cool/"
        title="梦桜庭院"
        loading="lazy"
        tabindex="-1"
        referrerpolicy="no-referrer"
        sandbox="allow-scripts allow-same-origin"
      />
    </div>
    <section
      aria-labelledby="login-title"
      class="w-full max-w-[26rem] rounded-3xl border border-card/80 bg-card/95 p-6 text-card-foreground shadow-2xl shadow-slate-950/15 backdrop-blur-xl sm:p-10"
    >
      <div class="mb-6 flex items-center gap-3 text-xl font-semibold tracking-tight sm:mb-8">
        <img
          src="/flower.svg"
          alt=""
          class="size-9"
        />
        {{ APP_NAME }}
      </div>
      <div
        aria-hidden="true"
        class="mb-4 flex gap-1.5"
      >
        <span class="h-1 w-8 rounded-full bg-brand" />
        <span :class="['h-1 w-8 rounded-full', step === 'email' ? 'bg-secondary' : 'bg-brand']" />
      </div>
      <h1
        id="login-title"
        class="text-2xl font-semibold tracking-tight sm:text-3xl"
      >
        {{ stepTitle }}
      </h1>
      <p class="mt-2 break-all text-sm text-muted-foreground">
        {{ step === 'email' ? '输入邮箱以继续访问你的金融工作台。' : email }}
      </p>
      <form
        class="mt-6 space-y-6 [&_input]:h-11 [&_input]:text-base"
        @submit="handleSubmit"
      >
        <div class="space-y-5">
          <FieldInput
            v-if="step === 'email'"
            id="email"
            v-model="email"
            type="email"
            label="邮箱"
            placeholder="请输入邮箱"
            :disabled="isSubmitting"
            autocomplete="email"
            data-testid="login-email"
            class="[&_input]:pr-10"
          >
            <template #trailing>
              <Mail class="pointer-events-none mr-1 size-4 text-muted-foreground" />
            </template>
          </FieldInput>

          <template v-if="step === 'password'">
            <FieldInput
              id="password"
              v-model="password"
              type="password"
              allow-toggle-password
              label="登录密码"
              placeholder="请输入密码"
              :disabled="isSubmitting"
              autofocus
              autocomplete="current-password"
              data-testid="login-password"
            />
          </template>

          <template v-if="step === 'setup'">
            <FieldInput
              id="password"
              v-model="password"
              type="password"
              allow-toggle-password
              label="设置密码"
              placeholder="至少 6 位"
              :disabled="isSubmitting"
              autofocus
              autocomplete="new-password"
              data-testid="login-password"
            />
            <FieldInput
              id="password-confirm"
              v-model="passwordConfirm"
              type="password"
              allow-toggle-password
              label="确认密码"
              placeholder="再次输入密码"
              :disabled="isSubmitting"
              autocomplete="new-password"
              data-testid="login-password-confirm"
            />
          </template>
        </div>

        <div v-if="setupSuccessMessage">
          <SettingsAlert
            title="设置成功"
            :message="setupSuccessMessage"
            variant="success"
          />
        </div>

        <div v-if="error">
          <SettingsAlert
            title="验证未通过"
            :message="isParsedApiError(error) ? error.message : String(error)"
            variant="error"
          />
        </div>
        <div class="space-y-2">
          <LoadingButton
            type="submit"
            variant="brand"
            size="lg"
            class="h-11 w-full"
            :disabled="isSubmitting"
            :loading="isSubmitting"
            :loading-text="loadingText"
            data-testid="login-submit"
          >
            {{ submitLabel }} <ArrowRight class="size-4" />
          </LoadingButton>

          <Button
            v-if="step !== 'email'"
            type="button"
            variant="ghost"
            class="w-full"
            :disabled="isSubmitting"
            data-testid="login-back"
            @click="resetToEmailStep"
          >
            使用其他邮箱
          </Button>
        </div>
      </form>
    </section>
  </main>
</template>

<style scoped>
.login-page {
  background: linear-gradient(145deg, #dceced, #fff1f6 55%, #eae4ff);
}

.login-page:where(.dark *) {
  background: linear-gradient(145deg, #162540, #282038 55%, #0a1025);
}

/* Crop the garden's own controls and leave the illustration beside the form. */
.login-scene iframe {
  position: absolute;
  left: -35%;
  width: calc(135% + 108px);
  height: 100%;
  border: 0;
}

@media (width < 48rem) {
  .login-scene iframe {
    top: -13%;
    left: -100px;
    width: calc(100% + 200px);
    height: 80%;
    mask-image: linear-gradient(black 79%, transparent);
  }
}
</style>
