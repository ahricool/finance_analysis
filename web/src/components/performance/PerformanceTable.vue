<script setup lang="ts" generic="T extends object">
import { computed, ref, watch } from 'vue';
import { useTableSort, sortField, sortTime } from '@/composables/useTableSort';
import AppPagination from '@/components/app/AppPagination.vue';
import InstrumentTable from '@/components/market-data/instrument-table/InstrumentTable.vue';
import SortableTableHeader from '@/components/stocks/SortableTableHeader.vue';
import { formatDateTime } from '@/utils/format';
import { duration, num, pct } from './display';

const props = defineProps<{ rows: T[]; columns: Record<string, string>; active?: T; actionable?: boolean }>();
defineEmits<{ choose: [row: T] }>();
const page = ref(1);
const isTime = (key: string) => ['start', 'end', 'closed', 'opened'].includes(key);
const enabled = (row: T) => props.actionable && sortField(row, 'i') !== -1;
const table = useTableSort<T>(() => props.rows, (row, key) => {
  const value = sortField(row, key);
  return isTime(key) ? sortTime(value as string | null) : value;
});
watch([() => props.rows, () => table.sortKey, () => table.direction], () => page.value = 1);
const visible = computed(() => table.sorted.slice((page.value - 1) * 12, page.value * 12));
function show(row: T, key: string) {
  const value = sortField(row, key);
  if (value == null) return '—';
  if (isTime(key)) return formatDateTime(String(value));
  if (typeof value !== 'number') return String(value);
  if (['rate', 'cagr', 'max_drawdown', 'win_rate', 'mfe', 'mae', 'capture', 'contribution', 'cost_drag'].includes(key)) return pct(value);
  if (key === 'duration') return duration(value);
  if (key === 'leverage') return value + '×';
  return num(value, ['count','loss_streak'].includes(key) ? 0 : ['entry','exit'].includes(key) ? 8 : 4);
}
</script>

<template>
  <div class="overflow-hidden rounded-lg border">
    <InstrumentTable
      :charts="false"
      class="min-w-max text-sm tabular-nums"
    >
      <thead class="bg-muted/50">
        <tr>
          <SortableTableHeader
            v-for="(title,key,index) in columns"
            :key="key"
            :class="{ 'instrument-column': !index }"
            :label="title"
            v-bind="table.header(String(key))"
          />
        </tr>
      </thead>
      <tbody>
        <tr
          v-for="(row,i) in visible"
          :key="i"
          class="border-t hover:bg-muted/50"
          :class="[active === row && 'bg-primary/10', enabled(row) && 'cursor-pointer']"
          @click="enabled(row) && $emit('choose', row)"
        >
          <td
            v-for="(_,key,index) in columns"
            :key="key"
            class="whitespace-nowrap px-4 py-3"
            :class="{ 'instrument-column': !index }"
          >
            <button
              v-if="!index && enabled(row)"
              class="font-medium text-primary hover:underline"
              type="button"
              @click.stop="$emit('choose', row)"
            >
              {{ show(row, String(key)) }}
            </button>
            <template v-else>
              {{ show(row, String(key)) }}
            </template>
          </td>
        </tr>
      </tbody>
    </InstrumentTable>
  </div>
  <AppPagination
    :current-page="page"
    :total-pages="Math.ceil(rows.length / 12)"
    @page-change="page = $event"
  />
</template>
