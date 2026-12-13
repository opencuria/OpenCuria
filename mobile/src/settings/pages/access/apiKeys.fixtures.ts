/** API keys and permissions shared by the API key page tests. */
import type {
  ApiKey,
  ApiKeyPermission,
} from "@opencuria/client/types/credentials";

export const permissions: ApiKeyPermission[] = [
  {
    value: "skills:read",
    label: "",
    description: "Read skills",
    group: "skills",
  },
  {
    value: "skills:write",
    label: "",
    description: "Write skills",
    group: "skills",
  },
];

export const key = (overrides: Partial<ApiKey> = {}): ApiKey => ({
  id: "k1",
  name: "n8n",
  key_prefix: "kai_ab12",
  is_active: true,
  created_at: "2026-10-01T00:00:00Z",
  last_used_at: null,
  expires_at: null,
  permissions: ["skills:read", "skills:write"],
  ...overrides,
});
