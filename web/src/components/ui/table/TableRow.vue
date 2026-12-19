<script setup lang="ts">
import type { HTMLAttributes } from 'vue'; import { cn } from '@/utils/cn'; const props = defineProps<{ class?: HTMLAttributes['class'] }>();
</script>
<template>
  <tr
    data-slot="table-row"
    :class="cn('border-b border-border/75 transition-colors hover:bg-muted/70 data-[state=selected]:bg-accent', props.class)"
  >
    <slot />
  </tr>
</template>
