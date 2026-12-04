<script setup lang="ts">
import type { OpportunityTracking } from '@/api/opportunityAlert';
import { directions, opportunityKinds } from '@/components/intraday-options/labels';
import { formatDateTime } from '@/utils/format';
defineProps<{ state?: OpportunityTracking; unavailable: boolean; now: Date }>();
const price = (value: number | null) => value?.toLocaleString('zh-CN', { maximumSignificantDigits: 8 }) ?? '—';
</script>
<template>
  <div
    v-if="state || unavailable"
    class="mt-1 max-w-64 space-y-0.5 whitespace-normal text-xs"
  >
    <p
      v-if="unavailable"
      class="text-muted-foreground"
    >
      跟踪状态更新失败
    </p>
    <template v-if="state">
      <strong v-if="state.direction">提醒跟踪 · {{ directions[state.direction] }}</strong>
      <strong v-else-if="state.exit">跟踪已结束 · {{ state.exit.reason }}</strong>
      <span v-else>{{ state.action || '已开启 · 等待确认' }}</span>
      <p v-if="state.direction">
        参考 {{ price(state.entry) }} · 保护 {{ price(state.stop) }}
      </p>
      <p
        v-if="state.direction && state.as_of && now.getTime() - Date.parse(state.as_of) >= 90_000"
        class="text-muted-foreground"
      >
        等待新分钟线 · 上次评估 {{ formatDateTime(state.as_of) }}
      </p>
      <details
        v-if="state.event_at"
        class="text-muted-foreground"
        @click.stop
        @keydown.stop
      >
        <summary class="cursor-pointer">
          最近跟踪事件 {{ formatDateTime(state.event_at) }}
        </summary>
        <p v-if="state.action">
          {{ state.action }}
        </p>
        <p v-if="state.signals.length">
          {{ state.signals.map(s => directions[s.direction] + opportunityKinds[s.kind] + (s.status === 'extended' ? '（延伸）' : '（确认）')).join('、') }}
        </p>
        <p v-if="state.exit">
          上次{{ directions[state.exit.direction] }}结束 · {{ state.exit.reason }} · {{ formatDateTime(state.exit.at) }}
        </p>
        <p v-if="state.direction && state.opened_at">
          跟踪开始 {{ formatDateTime(state.opened_at) }}
        </p>
        <p v-if="state.as_of">
          最近评估 {{ formatDateTime(state.as_of) }}
        </p>
      </details>
    </template>
  </div>
</template>
