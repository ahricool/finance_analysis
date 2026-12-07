<script setup lang="ts">
import { ref } from 'vue';
import { notificationsApi, type NotificationPreview } from '@/api/notifications';
import { getParsedApiError, type ParsedApiError } from '@/api/error';
import AppApiErrorAlert from '@/components/app/AppApiErrorAlert.vue';
import { formatDateTimeInDisplayTimezone } from '@/utils/format';
import { renderMarkdownToHtml } from '@/utils/renderMarkdown';

const props = defineProps<{ item: NotificationPreview; category: string; level: string }>();
const expanded = ref(false);
const content = ref<string>();
const error = ref<ParsedApiError | null>(null);
const loading = ref(false);
async function toggle() {
  expanded.value = !expanded.value;
  if (!expanded.value || loading.value || content.value !== undefined) return;
  loading.value = true;
  error.value = null;
  try { content.value = (await notificationsApi.detail(props.item.id)).content; }
  catch (cause) { error.value = getParsedApiError(cause); }
  finally { loading.value = false; }
}
</script>

<template>
  <li class="relative min-w-0 pb-6 pl-5 last:pb-1">
    <span
      aria-hidden="true"
      class="absolute -left-[5px] top-1.5 size-2 rounded-full bg-primary"
    />
    <div class="flex flex-wrap items-center gap-x-3 text-xs text-muted-foreground">
      <time :datetime="item.createdAt">{{ formatDateTimeInDisplayTimezone(item.createdAt) }}</time>
      <span>{{ category }}</span>
      <span :class="{ 'text-destructive': ['error', 'critical'].includes(item.severity) }">{{ level }}</span>
    </div>
    <h3 class="my-1 break-words font-medium">
      {{ item.title }}
    </h3>
    <p
      v-if="!expanded"
      class="whitespace-pre-wrap break-words text-sm"
    >
      {{ item.contentPreview.replace(/[\r\n\u2028\u2029]+/g, ' ') }}{{ item.hasMore ? '…' : '' }}
    </p>
    <p
      v-else-if="loading"
      class="text-sm text-muted-foreground"
    >
      加载消息中…
    </p>
    <AppApiErrorAlert
      v-else-if="error"
      :error="error"
    />
    <!-- eslint-disable vue/no-v-html -- renderMarkdownToHtml sanitizes with DOMPurify. -->
    <div
      v-else
      class="prose prose-sm max-w-none overflow-x-auto break-words dark:prose-invert"
      v-html="renderMarkdownToHtml(content || '')"
    />
    <!-- eslint-enable vue/no-v-html -->
    <button
      v-if="item.hasMore"
      type="button"
      :aria-expanded="expanded"
      class="mt-1 text-sm text-primary hover:underline"
      @click="toggle"
    >
      {{ expanded ? '收起' : '展开全文' }}
    </button>
  </li>
</template>
