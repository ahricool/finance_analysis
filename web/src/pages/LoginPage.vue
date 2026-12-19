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
  <main class="grid min-h-dvh grid-rows-[auto_1fr] bg-card lg:grid-rows-1 lg:grid-cols-[1.1fr_1fr]">
    <div class="login-art relative isolate flex items-center overflow-hidden bg-slate-950 px-6 py-8 text-white sm:px-12 lg:items-start lg:p-[7vw]">
      <div class="relative z-10">
        <img
          src="/flower.svg"
          alt=""
          class="mb-4 size-11 rounded-xl bg-rose-50 p-1 lg:mb-8 lg:size-14"
        />
        <p class="text-3xl font-semibold tracking-tight lg:text-[clamp(2.25rem,3.7vw,4.5rem)] lg:leading-tight">
          {{ APP_NAME }}
        </p>
        <p class="mt-2 text-sm tracking-widest text-slate-300 lg:mt-4 lg:text-lg">
          多市场投资研究工作台
        </p>
      </div>
      <svg
        viewBox="0 0 720 600"
        preserveAspectRatio="none"
        aria-hidden="true"
        class="absolute inset-y-0 left-0 h-full w-full opacity-25 lg:inset-x-0 lg:top-auto lg:h-[64%] lg:opacity-100"
      >
        <defs>
          <linearGradient id="spectrum">
            <stop stop-color="#74d7ff" />
            <stop
              offset=".45"
              stop-color="#a594ff"
            />
            <stop
              offset="1"
              stop-color="#ff93bb"
            />
          </linearGradient>
        </defs>
        <g
          fill="none"
          stroke="url(#spectrum)"
          stroke-width="1.1"
        >
          <path
            v-for="i in 55"
            :key="i"
            :opacity="1 - i / 64"
            :d="`M-10 ${240 + 4*i} C180 ${440 - 8*i} 230 ${20 + 11*i} 420 ${200 + 3*i} S640 ${190 - 5*i} 740 ${70 + 7*i}`"
          />
        </g>
      </svg>
    </div>
    <div class="flex items-start justify-center px-6 py-12 lg:items-center lg:px-12">
      <div class="w-full max-w-sm">
        <div
          aria-hidden="true"
          class="mb-6 flex gap-1.5"
        >
          <span class="h-1 w-8 rounded-full bg-brand" />
          <span :class="['h-1 w-8 rounded-full', step === 'email' ? 'bg-secondary' : 'bg-brand']" />
        </div>
        <h1 class="text-2xl font-semibold tracking-tight sm:text-3xl">
          {{ stepTitle }}
        </h1>
        <p class="mt-2 break-all text-sm text-muted-foreground">
          {{ step === 'email' ? '输入邮箱以继续访问你的金融工作台。' : email }}
        </p>
        <form
          class="mt-8 space-y-6 [&_input]:h-11"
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
      </div>
    </div>
  </main>
</template>

<style scoped>
.login-art {
  background-image:
    radial-gradient(ellipse at 105% 65%, rgb(186 63 136 / 32%), transparent 44%),
    radial-gradient(ellipse at 12% 75%, rgb(64 95 208 / 42%), transparent 58%),
    linear-gradient(145deg, #162540, #0a1025 75%);
}
</style>
