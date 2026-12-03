<script setup lang="ts">
import type { PopoverAnchorProps } from 'reka-ui'
import { PopoverAnchor } from 'reka-ui'
import { definedProps } from '@/lib/utils'

const props = defineProps<PopoverAnchorProps>()
</script>

<template>
  <PopoverAnchor data-slot="popover-anchor" v-bind="definedProps(props)">
    <slot />
  </PopoverAnchor>
</template>
