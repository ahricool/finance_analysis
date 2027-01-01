<script setup lang="ts">
import { ref, watch } from 'vue';
import type { BusinessProfile } from '@/api/stocks';
import { readBusinessProfile } from './businessProfiles';

const props = defineProps<{ code: string }>();
const profile = ref<BusinessProfile>();
const failed = ref(false);
const attempt = ref(0);

watch([() => props.code, attempt], async ([code], _, cleanup) => {
  profile.value = undefined;
  failed.value = false;
  if (!/\.(SH|SZ|BJ|US|HK)$/i.test(code)) return;
  const controller = new AbortController();
  cleanup(() => controller.abort());
  try {
    const result = await readBusinessProfile(code.toUpperCase(), controller.signal);
    if (!controller.signal.aborted) profile.value = result;
  } catch {
    if (!controller.signal.aborted) failed.value = true;
  }
}, { immediate: true });
</script>

<template>
  <p
    v-if="profile"
    data-testid="stock-business-profile"
    class="my-2 max-w-prose text-left text-sm leading-6 break-words text-foreground"
  >
    <span class="mr-2 font-medium text-muted-foreground">主营业务</span>{{ profile.text }}
  </p>
  <button
    v-else-if="failed"
    type="button"
    class="my-2 text-xs text-muted-foreground underline"
    @click="attempt++"
  >
    重试加载主营业务
  </button>
</template>
