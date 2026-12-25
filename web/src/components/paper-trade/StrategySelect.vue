<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import FieldSelect from '@/components/forms/FieldSelect.vue';
import { loadCatalog, selectStrategy, type Catalog, type Environment } from '@/api/cryptoStrategy';
import { getParsedApiError, type ParsedApiError } from '@/api/error';
import AppApiErrorAlert from '@/components/app/AppApiErrorAlert.vue';

const props = defineProps<{ environment: Environment; disabled?: boolean }>();
const emit = defineEmits<{ changed: [] }>();
const catalog = ref<Catalog>();
const current = computed(() => catalog.value?.selected[props.environment]);
const options = computed(() => (catalog.value?.items ?? [])
  .filter(item => item.selectable || item.key === current.value)
  .map(item => ({ value: item.key, label: item.name, disabled: !item.selectable })));
const pending = computed(() => options.value.some(item => item.disabled));
const busy = ref(false);
const error = ref<ParsedApiError | null>(null);
const canEnable = computed(() => Boolean(catalog.value && !busy.value && !error.value
  && (!current.value || options.value.some(item => item.value === current.value && !item.disabled))));
let generation = 0;
async function load() {
  const request = ++generation;
  catalog.value = undefined;
  try {
    const result = await loadCatalog();
    if (request !== generation) return;
    catalog.value = result;
    error.value = null;
  } catch (e) {
    if (request === generation) error.value = getParsedApiError(e);
  }
}
defineExpose({ canEnable, refresh: load });
async function change(value: string) {
  if (props.disabled || busy.value || !options.value.some(item => item.value === value && !item.disabled)) return;
  busy.value = true;
  try {
    await selectStrategy(props.environment, value);
    emit('changed');
    await load();
  }
  catch (e) { error.value = getParsedApiError(e); }
  finally { busy.value = false; }
}
onMounted(load);
</script>

<template>
  <div class="space-y-2 border-t pt-4">
    <FieldSelect
      label="交易策略"
      :model-value="current ?? ''"
      :disabled="disabled || busy || !catalog"
      :options="options"
      @change="change"
    />
    <p
      v-if="pending"
      class="text-xs text-amber-700 dark:text-amber-400"
    >
      当前策略待验证。已开启的账户仍按原规则交易，关闭后需先切换策略才能重新开启。
    </p>
    <p class="text-xs text-muted-foreground">
      切换时结束上一执行期，收益仅统计策略持仓。
    </p>
    <AppApiErrorAlert
      v-if="error"
      :error="error"
      action-label="刷新"
      @action="load"
    />
  </div>
</template>
