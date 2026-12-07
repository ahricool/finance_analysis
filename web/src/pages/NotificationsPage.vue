<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref, watch } from 'vue';
import { notificationsApi, type NotificationPreview, type NotificationQuery } from '@/api/notifications';
import { getParsedApiError, type ParsedApiError } from '@/api/error';
import PageHeader from '@/components/layout/PageHeader.vue';
import AppApiErrorAlert from '@/components/app/AppApiErrorAlert.vue';
import AppDateTimePicker from '@/components/app/AppDateTimePicker.vue';
import AppPagination from '@/components/app/AppPagination.vue';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import NotificationEntry from '@/components/NotificationEntry.vue';
import { openNotificationStream } from '@/api/notificationStream';
import { displayTimezoneLabel, getDisplayTimezone, localDateTimeToUtcIso } from '@/utils/format';

const keyword = ref('');
const selectedTypes = ref<string[]>([]);
const connection = ref('');
let disconnect: (() => void) | undefined;
const severity = ref('all');
const startTime = ref('');
const endTime = ref('');
const items = ref<NotificationPreview[]>([]);
const total = ref(0);
const page = ref(1);
const pageSize = 20;
const loading = ref(false);
const error = ref<ParsedApiError | null>(null);
const types: Record<string, string> = {
  research: '研究报告', market: '市场提醒', opportunity: '短线机会', trade: '策略成交',
  calendar: '财经日历', risk: '风险控制', system: '系统异常',
};
const levels: Record<string, string> = { debug: '调试', info: '信息', warning: '警告', error: '错误', critical: '严重' };
const totalPages = computed(() => Math.ceil(total.value / pageSize));
const invalidRange = computed(() => !!startTime.value && !!endTime.value && startTime.value > endTime.value);
let listRequest = 0;
let applied: NotificationQuery = {};

async function load(targetPage = 1) {
  disconnect?.();
  const request = ++listRequest;
  const query = { ...applied, page: targetPage, page_size: pageSize };
  items.value = [];
  page.value = targetPage;
  loading.value = true;
  error.value = null;
  try {
    const result = await notificationsApi.list(query);
    if (request !== listRequest) return;
    items.value = result.items;
    total.value = result.total;
    page.value = result.page;
  } catch (cause) {
    if (request === listRequest) error.value = getParsedApiError(cause);
  } finally {
    if (request === listRequest) {
      loading.value = false;
      disconnect = openNotificationStream(query, result => {
        if (request !== listRequest) return;
        error.value = null;
        items.value = result.items;
        total.value = result.total;
      }, value => { connection.value = value; });
    }
  }
}
function search() {
  if (invalidRange.value) return;
  applied = {
    keyword: keyword.value.trim() || undefined,
    message_type: selectedTypes.value.length ? [...selectedTypes.value] : undefined,
    severity: severity.value === 'all' ? undefined : severity.value,
    start_time: startTime.value ? localDateTimeToUtcIso(startTime.value) : undefined,
    end_time: endTime.value ? localDateTimeToUtcIso(endTime.value) : undefined,
  };
  void load();
}
function reset() {
  keyword.value = ''; selectedTypes.value = []; severity.value = 'all';
  startTime.value = ''; endTime.value = '';
  search();
}
watch(getDisplayTimezone, (zone, previousZone) => {
  // Preserve the applied UTC query and any unsubmitted edits across a menu change.
  const formatter = new Intl.DateTimeFormat('sv-SE', {
    timeZone: zone, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
    hourCycle: 'h23',
  });
  for (const input of [startTime, endTime]) {
    if (input.value) input.value = formatter.format(new Date(localDateTimeToUtcIso(input.value, previousZone))).replace(' ', 'T');
  }
});
onMounted(() => void load());
onBeforeUnmount(() => { listRequest++; disconnect?.(); });
</script>

<template>
  <div class="page-shell">
    <PageHeader
      title="消息中心"
      en="Notifications"
      description="查看分析报告、市场提醒与系统消息。"
    />
    <form
      class="space-y-3 rounded-xl border bg-card p-4"
      @submit.prevent="search"
    >
      <div class="grid sm:grid-cols-2 lg:grid-cols-4 items-end gap-3">
        <div class="space-y-2">
          <Label for="notification-keyword">关键词</Label>
          <Input
            id="notification-keyword"
            v-model="keyword"
            placeholder="搜索标题或内容"
          />
        </div>
        <div class="space-y-2">
          <Label for="notification-severity">严重级别</Label>
          <Select v-model="severity">
            <SelectTrigger id="notification-severity">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">
                全部级别
              </SelectItem>
              <SelectItem
                v-for="(label, value) in levels"
                :key="value"
                :value="value"
              >
                {{ label }}
              </SelectItem>
            </SelectContent>
          </Select>
        </div>
        <AppDateTimePicker
          v-model="startTime"
          :label="`开始时间（${displayTimezoneLabel()}）`"
        />
        <AppDateTimePicker
          v-model="endTime"
          :label="`结束时间（${displayTimezoneLabel()}）`"
        />
      </div>
      <fieldset class="flex flex-wrap gap-2">
        <legend class="mb-2 text-sm font-medium">
          消息类型
        </legend>
        <label
          v-for="(label, value) in types"
          :key="value"
          class="flex cursor-pointer items-center gap-2 rounded-full border px-3 py-1 text-sm has-checked:border-primary has-checked:bg-muted"
        >
          <input
            v-model="selectedTypes"
            type="checkbox"
            :value="value"
            class="accent-primary"
          >
          {{ label }}
        </label>
      </fieldset>
      <p
        v-if="invalidRange"
        class="text-sm text-destructive"
        role="alert"
      >
        开始时间不能晚于结束时间。
      </p>
      <div class="flex justify-end gap-2">
        <Button
          type="button"
          variant="outline"
          @click="reset"
        >
          重置
        </Button>
        <Button
          type="submit"
          :disabled="invalidRange || loading"
        >
          查询
        </Button>
      </div>
    </form>
    <AppApiErrorAlert
      v-if="error"
      :error="error"
      action-label="重试"
      @action="load(page)"
    />
    <section
      aria-label="消息时间线"
      :aria-busy="loading"
      class="rounded-xl border bg-card px-5 py-4"
    >
      <header class="mb-4 flex items-center justify-between border-b pb-3">
        <h2 class="font-semibold">
          消息动态
        </h2>
        <span class="text-xs text-muted-foreground">{{ connection }}</span>
      </header>
      <p
        v-if="!items.length"
        class="py-10 text-center text-muted-foreground"
      >
        {{ loading ? '加载消息中…' : '暂无符合条件的消息' }}
      </p>
      <ol
        v-else
        class="ml-1 border-l"
      >
        <NotificationEntry
          v-for="item in items"
          :key="item.id"
          :item="item"
          :category="types[item.messageType] || item.messageType"
          :level="levels[item.severity] || item.severity"
        />
      </ol>
    </section>
    <div class="flex items-center justify-between">
      <p class="text-sm text-muted-foreground">
        共 {{ total }} 条消息
      </p>
      <AppPagination
        :current-page="page"
        :total-pages="totalPages"
        @page-change="load"
      />
    </div>
  </div>
</template>
