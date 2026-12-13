<script setup lang="ts">
/** Amazon Bedrock credentials: access keys or a bearer token, and the region. */
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import type { ProviderAccountForm } from '@opencuria/chat-core/providerAccounts'

defineProps<{
  /** Placeholder of secret fields: how to keep a saved secret. */
  keepSecretPlaceholder: string
}>()

const authMethod = defineModel<ProviderAccountForm['bedrockAuthMethod']>('authMethod', {
  required: true,
})
const accessKeyId = defineModel<string>('accessKeyId', { required: true })
const secretAccessKey = defineModel<string>('secretAccessKey', { required: true })
const sessionToken = defineModel<string>('sessionToken', { required: true })
const bearerToken = defineModel<string>('bearerToken', { required: true })
const region = defineModel<string>('region', { required: true })
</script>

<template>
  <Tabs v-model="authMethod"
    ><TabsList class="grid w-full grid-cols-2"
      ><TabsTrigger value="access_keys">Access keys</TabsTrigger
      ><TabsTrigger value="bearer">Bearer token</TabsTrigger></TabsList
    ><TabsContent value="access_keys" class="mt-4 space-y-3"
      ><div class="space-y-2">
        <Label for="bedrock-access-key-id">Access key ID</Label
        ><Input
          id="bedrock-access-key-id"
          v-model="accessKeyId"
          autocomplete="off"
          placeholder="AKIA…"
        />
      </div>
      <div class="space-y-2">
        <Label for="bedrock-secret-access-key">Secret access key</Label
        ><Input
          id="bedrock-secret-access-key"
          v-model="secretAccessKey"
          type="password"
          autocomplete="off"
          :placeholder="keepSecretPlaceholder"
        />
      </div>
      <div class="space-y-2">
        <Label for="bedrock-session-token">Session token (optional)</Label
        ><Input
          id="bedrock-session-token"
          v-model="sessionToken"
          type="password"
          autocomplete="off"
          :placeholder="keepSecretPlaceholder"
        /></div></TabsContent
    ><TabsContent value="bearer" class="mt-4 space-y-3"
      ><div class="space-y-2">
        <Label for="bedrock-bearer-token">Bearer token</Label
        ><Input
          id="bedrock-bearer-token"
          v-model="bearerToken"
          type="password"
          autocomplete="off"
          :placeholder="keepSecretPlaceholder"
        /></div></TabsContent
  ></Tabs>
  <div class="space-y-2">
    <Label for="bedrock-region">Region</Label
    ><Input id="bedrock-region" v-model="region" placeholder="us-east-1" />
  </div>
</template>
