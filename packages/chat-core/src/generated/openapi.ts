// Generated from contracts/openapi.json by openapi-typescript. Do not edit:
// change the API, run `python manage.py export_openapi` in backend/, then
// `npm run generate:openapi`.

export interface paths {
    "/api/v1/agent-configs/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List per-agent model/effort configs
         * @description Return one row per configurable agent (defaults when unstored).
         */
        get: operations["apps_harness_api_settings_list_org_agent_configs"];
        /**
         * Save (bulk upsert) per-agent model/effort configs
         * @description Validate and upsert per-agent configs (organization admins only).
         */
        put: operations["apps_harness_api_settings_save_org_agent_configs"];
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/apps/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Apps
         * @description Apps agents published to the signed-in user, newest activity first.
         */
        get: operations["apps_mobile_apps_api_list_apps"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/apps/{app_id}/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get App
         * @description One app with its retained versions.
         */
        get: operations["apps_mobile_apps_api_get_app"];
        put?: never;
        post?: never;
        /**
         * Delete App
         * @description Delete an app from the server; installed copies stay on devices.
         */
        delete: operations["apps_mobile_apps_api_delete_app"];
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/apps/{app_id}/gateway-session/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Create Gateway Session
         * @description Token that lets the running app reach processes of its workspace.
         *
         *     The app calls ``http://<process>.opencuria.local``; the OpenCuria app
         *     forwards those requests through the gateway with this token. Opening a
         *     backend can start its process and resume a stopped workspace.
         */
        post: operations["apps_mobile_apps_api_create_gateway_session"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/apps/{app_id}/versions/{version_id}/files/{sha256}/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Download File
         * @description Download a bundle, asset or icon of a version by its SHA-256.
         */
        get: operations["apps_mobile_apps_api_download_file"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/apps/{app_id}/versions/{version_id}/manifest/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get Manifest
         * @description Install manifest of a version for ``platform`` (``android`` or ``ios``).
         */
        get: operations["apps_mobile_apps_api_get_manifest"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/api-key-permissions/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List available API key permissions
         * @description Return all available permission strings with descriptions.
         */
        get: operations["apps_accounts_api_list_api_key_permissions"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/api-keys/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List API keys
         * @description Return all API keys for the authenticated user. Raw tokens are never returned.
         */
        get: operations["apps_accounts_api_list_api_keys"];
        put?: never;
        /**
         * Create API key
         * @description Create a new long-lived API key.
         *
         *     The raw token is returned **once** in the response and cannot be retrieved again.
         *     Store it securely — opencuria only stores a SHA-256 hash.
         */
        post: operations["apps_accounts_api_create_api_key"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/api-keys/{key_id}/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        post?: never;
        /**
         * Revoke API key
         * @description Revoke an API key.
         *
         *     Sets ``is_active=False`` immediately. The key can no longer be used
         *     for authentication. Only the owner can revoke their own keys.
         */
        delete: operations["apps_accounts_api_delete_api_key"];
        options?: never;
        head?: never;
        /**
         * Update API key permissions
         * @description Update the permissions of an existing API key.
         */
        patch: operations["apps_accounts_api_update_api_key"];
        trace?: never;
    };
    "/api/v1/auth/connected-apps/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List connected apps
         * @description Return the MCP endpoint's URL and the apps connected to the account.
         */
        get: operations["apps_oauth_server_api_list_connected_apps"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/connected-apps/{grant_id}/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        post?: never;
        /**
         * Disconnect an app
         * @description End an app's access to the account at once.
         */
        delete: operations["apps_oauth_server_api_revoke_connected_app"];
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/login/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Login with email and password
         * @description Authenticate user, open a login session and return its JWT tokens.
         */
        post: operations["apps_accounts_api_login"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/logout/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Sign out this device
         * @description End the session of this request: its tokens, previews and desktop viewers.
         *
         *     The user's other devices stay signed in.
         */
        post: operations["apps_accounts_api_logout"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/me/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get current user
         * @description Return the authenticated user's profile with organization memberships.
         */
        get: operations["apps_accounts_api_me"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        /**
         * Update own profile
         * @description Rename the signed-in user; the email address stays fixed.
         */
        patch: operations["apps_organizations_api_member_profile_update_me"];
        trace?: never;
    };
    "/api/v1/auth/password/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Change password
         * @description Set a new password and sign out every device.
         *
         *     This device stays signed in: it gets the tokens of a new session. Wrong
         *     current passwords count as failed logins of the account.
         */
        post: operations["apps_accounts_api_change_password"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/password/forgot/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Email a password reset link
         * @description Email a reset link if the address has an account with a password.
         *
         *     The answer never tells whether it has: unknown addresses get 204 as well.
         *     409 when this instance sends no email.
         */
        post: operations["apps_accounts_api_forgot_password"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/password/reset/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Set a new password through a reset link
         * @description Set a new password, end the link and all access from before.
         *
         *     Every device is signed out; API keys and connected apps stop working.
         *
         *     The account's failed logins are forgotten, so it can sign in right away.
         */
        post: operations["apps_accounts_api_reset_password"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/password/reset/check/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Check a password reset link
         * @description Return the account of a link that still works, before a password is chosen.
         */
        post: operations["apps_accounts_api_check_password_reset"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/providers/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get available authentication providers
         * @description Return available login methods for the current deployment.
         */
        get: operations["apps_accounts_api_providers"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/refresh/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Refresh access token
         * @description Exchange a refresh token for a new token pair.
         */
        post: operations["apps_accounts_api_refresh"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/sessions/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List signed-in devices
         * @description Return the user's live sessions, most recently used first.
         */
        get: operations["apps_accounts_api_list_sessions"];
        put?: never;
        post?: never;
        /**
         * Sign out everywhere
         * @description End every session of the user, this one included, on every device.
         */
        delete: operations["apps_accounts_api_end_all_sessions"];
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/sessions/{session_id}/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        post?: never;
        /**
         * Sign out one device
         * @description End one session of the user: its tokens, previews and desktop viewers.
         */
        delete: operations["apps_accounts_api_end_session"];
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/sso/callback/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Exchange SSO authorization code for opencuria tokens
         * @description Validate external SSO login, open a login session and return its tokens.
         */
        post: operations["apps_accounts_api_sso_callback"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/captured-images/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List the current user's captured images with versions
         * @description List the caller's captured images with their versions.
         */
        get: operations["apps_runners_api_images_list_captured_images"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/captured-images/{captured_image_id}/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        /**
         * Rename a captured image
         * @description Rename one of the caller's captured images.
         */
        patch: operations["apps_runners_api_images_rename_captured_image"];
        trace?: never;
    };
    "/api/v1/captured-images/{captured_image_id}/workspaces/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Create a workspace from the latest version of a captured image
         * @description Create a workspace from the latest version of a captured image.
         */
        post: operations["apps_runners_api_images_create_workspace_from_captured_image"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/computer-use-config/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get the org-wide computer-use runtime config
         * @description Return the org computer-use config (defaults when unstored).
         */
        get: operations["apps_harness_api_settings_get_org_computer_use_config"];
        /**
         * Save (upsert) the org-wide computer-use runtime config
         * @description Validate and upsert the org computer-use config (organization admins only).
         */
        put: operations["apps_harness_api_settings_save_org_computer_use_config"];
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/credential-services/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List credential services
         * @description Return global and organization-owned services with activation state.
         */
        get: operations["apps_credentials_api_credentials_list_credential_services"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/credential-services/{service_id}/oauth/connect/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Connect
         * @description Start a fresh service-scoped OAuth authorization transaction.
         */
        post: operations["apps_credentials_api_oauth_connect"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/credentials/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List credentials
         * @description Return all credentials visible to the user in the active organization.
         *
         *     Includes personal credentials (owned by the user) and org credentials.
         */
        get: operations["apps_credentials_api_credentials_list_credentials"];
        put?: never;
        /**
         * Create a credential
         * @description Create a personal or organization credential.
         *
         *     Organization credentials require admin role. New credentials require an
         *     active service.
         */
        post: operations["apps_credentials_api_credentials_create_credential"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/credentials/{credential_id}/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        post?: never;
        /**
         * Delete a credential
         * @description Delete a credential.
         *
         *     Personal credentials: only owner may delete.
         *     Org credentials: only org admins may delete.
         *     Deletion is blocked only when an attached workspace would lose a required
         *     credential.
         */
        delete: operations["apps_credentials_api_credentials_delete_credential"];
        options?: never;
        head?: never;
        /**
         * Update a credential
         * @description Update a credential's name and/or value.
         *
         *     Personal credentials: only owner may edit.
         *     Org credentials: only org admins may edit.
         */
        patch: operations["apps_credentials_api_credentials_update_credential"];
        trace?: never;
    };
    "/api/v1/credentials/{credential_id}/oauth/disconnect/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        post?: never;
        /**
         * Disconnect
         * @description Clear OAuth grant material while preserving workspace attachments.
         */
        delete: operations["apps_credentials_api_oauth_disconnect"];
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/credentials/{credential_id}/oauth/reconnect/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Reconnect
         * @description Reconnect one explicit personal or organization credential row.
         */
        post: operations["apps_credentials_api_oauth_reconnect"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/credentials/{credential_id}/public-key/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get SSH public key
         * @description Return the SSH public key for a credential.
         */
        get: operations["apps_credentials_api_credentials_get_public_key"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/credentials/{credential_id}/usage/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List the uses of a website login
         * @description Return the newest uses of a credential, never its values.
         *
         *     Owners of personal credentials and admins of organization credentials see
         *     every use; other members see their own.
         */
        get: operations["apps_credentials_api_credentials_list_credential_usage"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/harness/conversations/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List harness conversations across the workspaces the caller uses
         * @description Return root sessions across the workspaces the caller may use in the org.
         *
         *     These are the caller's workspaces and those shared with them for use.
         */
        get: operations["apps_harness_api_conversations_list_harness_conversations"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/harness/engines/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List harness engines and personal connection status
         * @description Return available harnesses for the active organization and user.
         */
        get: operations["apps_harness_api_engines_list_harness_engines"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/harness/engines/{engine_id}/models/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List models supported by a harness engine
         * @description Return the selected-account-scoped engine catalog (also used by MCP).
         */
        get: operations["apps_harness_api_engines_list_engine_models"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/harness/sessions/{session_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        post?: never;
        /**
         * Delete a harness session
         * @description Delete a session, aborting any active run first.
         *
         *     Its starter deletes it, and so do members who manage its workspace.
         */
        delete: operations["apps_harness_api_sessions_delete_harness_session"];
        options?: never;
        head?: never;
        /**
         * Update a harness session (title)
         * @description Rename a harness session (owner-scoped).
         */
        patch: operations["apps_harness_api_sessions_patch_harness_session"];
        trace?: never;
    };
    "/api/v1/harness/sessions/{session_id}/abort": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Abort the active run of a harness session
         * @description Cancel the active run task and mark message/parts aborted.
         *
         *     A repeat with the same ``client_request_id`` is answered like the first one: it
         *     does not stop a run that started since.
         */
        post: operations["apps_harness_api_sessions_abort_harness_session"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/harness/sessions/{session_id}/fork": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Fork a harness session (read-only, works while busy)
         * @description Fork a session through the selected assistant answer.
         */
        post: operations["apps_harness_api_sessions_fork_harness_session"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/harness/sessions/{session_id}/message": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Send a follow-up prompt to a harness session
         * @description Start a follow-up run on an idle session (409 when busy).
         */
        post: operations["apps_harness_api_sessions_send_harness_message"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/harness/sessions/{session_id}/messages/{message_id}/edit": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Edit a user message and rerun the session from there
         * @description Edit a user message, drop the suffix, and start a rerun (409 busy).
         */
        post: operations["apps_harness_api_sessions_edit_harness_message"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/harness/sessions/{session_id}/messages/{message_id}/notice-dismiss": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Dismiss the stopped/failed notice of a harness message
         * @description Persist that the user dismissed one stopped/failed notice.
         */
        post: operations["apps_harness_api_conversations_dismiss_harness_notice"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/harness/sessions/{session_id}/mode": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        /**
         * Switch a harness session's plan|build mode (idle only)
         * @description Switch mode on an idle session (409 when a run is active).
         */
        patch: operations["apps_harness_api_sessions_set_harness_session_mode"];
        trace?: never;
    };
    "/api/v1/harness/sessions/{session_id}/parts/{part_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Load one full harness part by ID
         * @description Return full detail for one part in an owned session.
         */
        get: operations["apps_harness_api_conversations_get_harness_part"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/harness/sessions/{session_id}/permissions/{request_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Resolve a harness permission request
         * @description Resolve a pending permission request (once|always|reject).
         *
         *     A repeat with the same ``client_request_id`` is answered like the first one.
         */
        post: operations["apps_harness_api_conversations_resolve_harness_permission"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/harness/sessions/{session_id}/questions/{question_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Answer a harness question request
         * @description Submit answers for a pending question request (resumes the tool).
         *
         *     A repeat with the same ``client_request_id`` is answered like the first one.
         */
        post: operations["apps_harness_api_conversations_resolve_harness_question"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/harness/sessions/{session_id}/read": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Mark a harness session as read
         * @description Record that the user opened a harness session (dashboard unread).
         */
        post: operations["apps_harness_api_conversations_mark_harness_session_read"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/harness/sessions/{session_id}/scheduled-messages": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Schedule a message to be sent into a harness session later
         * @description Store a message the server sends at ``send_at``.
         *
         *     At that time it starts a turn like ``/message``, or steers the running turn
         *     like ``/steer`` while the agent is working. A repeat with the same
         *     ``client_message_id`` moves the message to its ``send_at``; 409
         *     ``message_already_sent`` once it was sent or withdrawn, 409
         *     ``execution_interrupted`` when sending it before was cut off, and 503 while that
         *     still goes on.
         */
        post: operations["apps_harness_api_scheduled_messages_schedule_harness_message"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/harness/sessions/{session_id}/scheduled-messages/{message_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        post?: never;
        /**
         * Withdraw a scheduled message before it is sent
         * @description Take the message back and return it, e.g. to edit it in the composer.
         */
        delete: operations["apps_harness_api_scheduled_messages_withdraw_harness_scheduled_message"];
        options?: never;
        head?: never;
        /**
         * Move a scheduled message to another time
         * @description Change ``send_at``; a failed message becomes pending again.
         */
        patch: operations["apps_harness_api_scheduled_messages_reschedule_harness_message"];
        trace?: never;
    };
    "/api/v1/harness/sessions/{session_id}/scheduled-messages/{message_id}/send": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Send a scheduled message now
         * @description Deliver the message immediately, exactly as at its scheduled time.
         *
         *     A failed delivery keeps the message with its reason and answers with the
         *     error, so the client can show it next to the message.
         */
        post: operations["apps_harness_api_scheduled_messages_send_harness_scheduled_message"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/harness/sessions/{session_id}/steer": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Send a message into the running turn of a harness session
         * @description Queue a message the active run picks up at its next step boundary.
         *
         *     Answers 409 ``no_active_run`` when the run already ended; clients then
         *     send the message as a regular prompt, with the same ``client_message_id``. A
         *     message still queued when the run settles automatically starts a follow-up run.
         *     409 ``message_already_sent``: a regular prompt already took this message.
         */
        post: operations["apps_harness_api_sessions_steer_harness_session"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/harness/sessions/{session_id}/steer/{steer_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        post?: never;
        /**
         * Withdraw a queued message before the running turn picked it up
         * @description Remove a queued message; 404 ``not_found`` once the run consumed it.
         *
         *     A repeat with the same ``client_request_id`` is answered like the first one.
         */
        delete: operations["apps_harness_api_sessions_withdraw_harness_steer"];
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/harness/sessions/{session_id}/timeline": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Load session messages with lightweight part projections
         * @description Return the session envelope without heavyweight detail fields.
         *
         *     All messages by default. ``limit`` keeps the newest ones of the range
         *     from ``since`` (inclusive) up to ``before`` (exclusive), both message
         *     positions; ``older_count`` is how many messages precede the returned ones.
         */
        get: operations["apps_harness_api_conversations_get_harness_timeline"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/harness/sessions/{session_id}/todos": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List todos of a harness session
         * @description Return persisted todos of a session (owner-scoped).
         */
        get: operations["apps_harness_api_conversations_list_harness_todos"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/harness/sessions/{session_id}/unread": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Mark a harness session as unread
         * @description Record that the user explicitly marked a harness session unread.
         */
        post: operations["apps_harness_api_conversations_mark_harness_session_unread"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/health/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Health Check
         * @description Answer load balancers and monitoring that the API is up.
         */
        get: operations["config_urls_health_check"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/image-definitions/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List image definitions
         * @description List the image recipes visible in the active organization.
         */
        get: operations["apps_runners_api_image_definitions_list_image_definitions"];
        put?: never;
        /**
         * Create image definition
         * @description Create an image recipe in the active organization.
         */
        post: operations["apps_runners_api_image_definitions_create_image_definition"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/image-definitions/{definition_id}/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        /**
         * Update image definition
         * @description Change an image recipe of the active organization.
         */
        patch: operations["apps_runners_api_image_definitions_update_image_definition"];
        trace?: never;
    };
    "/api/v1/image-definitions/{definition_id}/activate/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Activate image definition
         * @description Re-activate a deactivated definition.
         */
        post: operations["apps_runners_api_image_definitions_activate_image_definition"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/image-definitions/{definition_id}/duplicate/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Duplicate an image definition into this organization
         * @description Copy a visible image recipe into the active organization.
         */
        post: operations["apps_runners_api_image_definitions_duplicate_image_definition"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/image-definitions/{definition_id}/runner-builds/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List runner builds for image definition
         * @description List a recipe's builds, one per runner, without their logs.
         */
        get: operations["apps_runners_api_image_definitions_list_image_definition_runner_builds"];
        put?: never;
        /**
         * Assign runner and activate image definition
         * @description Assign a runner to a recipe and start its first build.
         */
        post: operations["apps_runners_api_image_definitions_create_image_definition_runner_build"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/image-definitions/{definition_id}/runner-builds/{runner_id}/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        /**
         * Update runner build status
         * @description Rebuild, activate or deactivate a recipe's build on one runner.
         */
        patch: operations["apps_runners_api_image_definitions_update_image_definition_runner_build"];
        trace?: never;
    };
    "/api/v1/image-definitions/{definition_id}/runner-builds/{runner_id}/log/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get runner build log
         * @description Return the log of a recipe's build on one runner.
         */
        get: operations["apps_runners_api_image_definitions_get_image_definition_runner_build_log"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/image-instances/deletions/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Image Deletions
         * @description List the organization's image deletion requests visible to the caller.
         */
        get: operations["apps_runners_api_images_list_image_deletions"];
        put?: never;
        /**
         * Request Image Deletion
         * @description Retire now and persist deferred or exact fingerprint-approved force intent.
         */
        post: operations["apps_runners_api_images_request_image_deletion"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/image-instances/deletions/preview/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Preview Image Deletion
         * @description Read-only structural cascade preview; no retirement or tasks.
         */
        post: operations["apps_runners_api_images_preview_image_deletion"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/image-instances/deletions/{request_id}/cancel/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Cancel Image Deletion
         * @description Cancel a deletion request that has not started removing resources.
         */
        post: operations["apps_runners_api_images_cancel_image_deletion"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/instance/update/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get Instance Update
         * @description Return the installed version and whether a newer release is out.
         *
         *     Once a day this asks the project's GitHub, for up to three seconds.
         */
        get: operations["apps_instance_api_get_instance_update"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        /**
         * Change Instance Update
         * @description Switch the daily check for a newer release on or off.
         */
        patch: operations["apps_instance_api_change_instance_update"];
        trace?: never;
    };
    "/api/v1/invitations/accept/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Join through an invitation link
         * @description Make the signed-in user a member; 403 when the link is for another address.
         */
        post: operations["apps_organizations_api_invitations_accept_invitation"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/invitations/preview/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Check an invitation link
         * @description Return the organization, address and role a link offers.
         *
         *     404 ``link_invalid`` for unknown, used, revoked and expired links alike.
         */
        post: operations["apps_organizations_api_invitations_preview_invitation"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/invitations/register/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Create the invited account and join
         * @description Create the account of the link's address, join and sign in.
         *
         *     409 ``account_exists`` when the address has an account: sign in instead.
         */
        post: operations["apps_organizations_api_invitations_register_invitation"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/licensing/organizations/{org_id}/windows/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get Windows licensing
         * @description Return the license model, product keys, licensed members and usage.
         */
        get: operations["apps_licensing_api_get_windows_licensing"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        /**
         * Update Windows licensing
         * @description Change the license model, KMS host, user license seats or running cap.
         */
        patch: operations["apps_licensing_api_update_windows_licensing"];
        trace?: never;
    };
    "/api/v1/licensing/organizations/{org_id}/windows/keys/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Add a Windows product key
         * @description Add a Retail or MAK key; it is encrypted and never returned.
         */
        post: operations["apps_licensing_api_add_windows_product_key"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/licensing/organizations/{org_id}/windows/keys/{key_id}/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        post?: never;
        /**
         * Delete a Windows product key
         * @description Delete a key that no workspace uses.
         */
        delete: operations["apps_licensing_api_delete_windows_product_key"];
        options?: never;
        head?: never;
        /**
         * Update a Windows product key
         * @description Change a key's label or seats; seats cannot drop below used seats.
         */
        patch: operations["apps_licensing_api_update_windows_product_key"];
        trace?: never;
    };
    "/api/v1/licensing/organizations/{org_id}/windows/users/{user_id}/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        /**
         * License a member for Windows
         * @description Grant a Windows user license to an active member.
         */
        put: operations["apps_licensing_api_grant_windows_user_license"];
        post?: never;
        /**
         * Revoke a Windows user license
         * @description Revoke a user license; running workspaces keep running.
         */
        delete: operations["apps_licensing_api_revoke_windows_user_license"];
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/notifications/capabilities/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Capabilities
         * @description Tell the app which push proxy and server key to register with.
         */
        get: operations["apps_notifications_api_capabilities"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/notifications/devices/{device_id}/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        /**
         * Register Device
         * @description Save this installation's opt-in, proxy handle and encryption key.
         */
        put: operations["apps_notifications_api_register_device"];
        post?: never;
        /**
         * Unregister Device
         * @description Revoke a device and its pending deliveries; repeated deletion is safe.
         */
        delete: operations["apps_notifications_api_unregister_device"];
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/notifications/devices/{device_id}/activity/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Activity Snapshot
         * @description Hydrate the lock-screen state after reconnect and foreground activation.
         */
        get: operations["apps_notifications_api_activity_snapshot"];
        /**
         * Register Activity
         * @description Report the Live Activity the device shows (its token handle), or none.
         */
        put: operations["apps_notifications_api_register_activity"];
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/oauth/requests/{request_id}/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Show an authorization request
         * @description Return what an app asks the signed-in user to approve.
         */
        get: operations["apps_oauth_server_api_get_consent"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/oauth/requests/{request_id}/decision/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Approve or deny an authorization request
         * @description Record the user's decision and return the app's URL to continue at.
         */
        post: operations["apps_oauth_server_api_decide_consent"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/org-credential-services/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List all credential services with activation status (admin only)
         * @description Return visible credential services with activation status for the org.
         */
        get: operations["apps_credentials_api_credentials_list_org_credential_services"];
        put?: never;
        /**
         * Create a credential service for organization settings
         * @description Create a new credential service and activate it for the current organization.
         */
        post: operations["apps_credentials_api_credentials_create_org_credential_service"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/org-credential-services/{service_id}/activation/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Toggle activation of a credential service for the org
         * @description Activate or deactivate a visible credential service for the org.
         *
         *     Credential service activation is independent of plugin activation.
         */
        post: operations["apps_credentials_api_credentials_toggle_org_credential_service_activation"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/organizations/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Create an organization
         * @description Create a new organization. The current user becomes admin.
         */
        post: operations["apps_organizations_api_organizations_create_organization"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/organizations/{org_id}/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get organization detail
         * @description Return an organization by ID. User must be a member.
         */
        get: operations["apps_organizations_api_organizations_get_organization"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/organizations/{org_id}/invitations/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List invitations
         * @description Return the open invitations, expired ones included, newest first.
         */
        get: operations["apps_organizations_api_members_list_invitations"];
        put?: never;
        /**
         * Invite someone by email
         * @description Invite an address; its link is returned once and mailed if email is on.
         *
         *     An open invitation of the address gets the new role and a new link.
         */
        post: operations["apps_organizations_api_members_create_invitation"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/organizations/{org_id}/invitations/{invitation_id}/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        post?: never;
        /**
         * Revoke an invitation
         * @description Delete the invitation; its link stops working.
         */
        delete: operations["apps_organizations_api_members_revoke_invitation"];
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/organizations/{org_id}/invitations/{invitation_id}/resend/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Renew an invitation's link
         * @description Give the invitation a new link for 7 days and mail it again if email is on.
         *
         *     The previous link stops working.
         */
        post: operations["apps_organizations_api_members_resend_invitation"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/organizations/{org_id}/members/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List members
         * @description Return every member of the organization with their role.
         */
        get: operations["apps_organizations_api_members_list_members"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/organizations/{org_id}/members/{user_id}/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        post?: never;
        /**
         * Remove a member
         * @description Remove another member; their live access ends, their workspaces stay.
         */
        delete: operations["apps_organizations_api_members_remove_member"];
        options?: never;
        head?: never;
        /**
         * Change a member's role
         * @description Make another member an admin or a member; 409 for one's own membership.
         */
        patch: operations["apps_organizations_api_members_change_member_role"];
        trace?: never;
    };
    "/api/v1/organizations/{org_id}/members/{user_id}/password-reset-link/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Create a password reset link for a member
         * @description Return a link, valid for a day, that lets the member set a new password.
         *
         *     Only for members whose every organization the admin administers.
         */
        post: operations["apps_organizations_api_members_create_password_reset_link"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/organizations/{org_id}/workspace-policy/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        /**
         * Update organization workspace policy
         * @description Update org-wide workspace inactivity settings.
         */
        patch: operations["apps_organizations_api_organizations_update_workspace_policy"];
        trace?: never;
    };
    "/api/v1/plugins/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List plugins
         * @description Return catalog, organization and the caller's personal plugins.
         *
         *     Members get only catalog and organization plugins released for the
         *     organization, without their MCP server configuration. Core capabilities
         *     are not plugins to choose; admins manage them under ``core/``.
         */
        get: operations["apps_plugins_api_list_plugins"];
        put?: never;
        /**
         * Create a plugin
         * @description Create a personal plugin, or (admins only) an organization plugin.
         */
        post: operations["apps_plugins_api_create_plugin"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/plugins/core/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List the organization's core capabilities
         * @description Return Computer Use, Apps & co. and whether they are on (admin only).
         *
         *     Core capabilities are on in every workspace unless switched off here.
         */
        get: operations["apps_plugins_api_list_core_plugins"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/plugins/core/{plugin_id}/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        /**
         * Switch a core capability on or off
         * @description Switch a core capability on or off for every workspace (admin only).
         */
        put: operations["apps_plugins_api_set_core_plugin"];
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/plugins/icons/{sha256}/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Download a plugin icon
         * @description Serve a sanitized plugin icon by its content hash (public, cacheable).
         */
        get: operations["apps_plugins_api_plugin_icon"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/plugins/import/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Fill the plugin editor from a Claude Code plugin
         * @description Convert a Claude Code plugin on GitHub into editor values.
         *
         *     Skills, commands (as skills), MCP servers, user config (as settings) and
         *     ``bin/`` (as setup) are taken over; ``notices`` name what was left out.
         */
        post: operations["apps_plugins_api_import_plugin"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/plugins/registry/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Search the MCP Registry
         * @description Search the official MCP Registry (third-party entries, not reviewed).
         */
        get: operations["apps_plugins_api_search_registry"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/plugins/registry/import/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Fill the plugin editor from an MCP Registry entry
         * @description Return editor values for a registry entry and store its icon.
         *
         *     Nothing else is saved: a person reviews the plugin before creating it.
         */
        post: operations["apps_plugins_api_import_registry_server"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/plugins/skills/files/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Store a skill file
         * @description Store the bytes of a skill file; save it with a plugin by its hash.
         */
        post: operations["apps_plugins_api_upload_skill_file"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/plugins/skills/import/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Import skills from GitHub or skills.sh
         * @description Read skill folders from a public GitHub repository (pinned commit).
         *
         *     Nothing is saved but the files: the editor shows the skills, marked as
         *     not reviewed by OpenCuria, and saves them with the plugin.
         */
        post: operations["apps_plugins_api_import_skills"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/plugins/skills/import/zip/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Import skills from a ZIP archive
         * @description Read the skill folders of an uploaded ZIP archive.
         */
        post: operations["apps_plugins_api_import_skills_zip"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/plugins/{plugin_id}/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        post?: never;
        /**
         * Delete a plugin
         * @description Delete a personal (owner) or organization (admin) plugin.
         */
        delete: operations["apps_plugins_api_delete_plugin"];
        options?: never;
        head?: never;
        /**
         * Update a plugin
         * @description Replace metadata and/or full component lists.
         *
         *     Owners change personal plugins, admins organization plugins; built-in
         *     plugins are read-only.
         */
        patch: operations["apps_plugins_api_update_plugin"];
        trace?: never;
    };
    "/api/v1/plugins/{plugin_id}/activation/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Release a plugin for the organization
         * @description Release or withdraw a catalog or organization plugin (admin only).
         *
         *     Enabling requires an enabled+published definition (409
         *     ``plugin_not_available`` otherwise); disabling always succeeds.
         */
        post: operations["apps_plugins_api_toggle_plugin_activation"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/plugins/{plugin_id}/skills/{skill_id}/file/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Download a file of a skill
         * @description Return one supporting file of a skill as an attachment.
         */
        get: operations["apps_plugins_api_skill_file"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/previews/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Open the web preview of a process
         * @description Return the preview of a persistent process, assigning it on first use.
         */
        post: operations["apps_previews_api_open_preview"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/previews/tls/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Whether a preview host may get a TLS certificate
         * @description Answer the proxy's on-demand TLS question (Caddy's ``ask``).
         *
         *     204 for the host of an existing preview, which then gets a certificate on
         *     its first visit; 404 for every other name.
         */
        get: operations["apps_previews_api_preview_certificate"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/previews/{key}/entry/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Issue a single-use entry URL of a preview
         * @description Return the URL that logs this browser into the preview at ``path``.
         *
         *     Its ticket works once and for a minute; the preview then keeps the
         *     browser logged in with a cookie of its own host until the session that
         *     asked ends.
         */
        post: operations["apps_previews_api_preview_entry"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/previews/{key}/test-logins/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List the test logins of a preview page's app
         * @description Return the test logins of ``http://localhost:<port>``, which the page shows.
         *
         *     *key* names the preview (or one of its port views); *port* is the
         *     workspace port of the page, as the preview's bridge reports it. The
         *     web app fills and copies them; secret website logins are never offered
         *     in previews.
         */
        get: operations["apps_previews_api_preview_test_logins"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/provider-config/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get the org-wide helper-model defaults
         * @description Return the organization's helper-model and voice defaults.
         */
        get: operations["apps_harness_api_settings_get_org_provider_config"];
        /**
         * Save the org-wide helper-model defaults
         * @description Save helper-model and voice defaults (organization admins only).
         *
         *     Agent models belong to AgentConfig.
         */
        put: operations["apps_harness_api_settings_save_org_provider_config"];
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/provider-config/accounts/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List visible connected provider accounts
         * @description List connected private/shared accounts visible to the current user.
         */
        get: operations["apps_harness_api_provider_accounts_list_provider_accounts"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/provider-config/accounts/{provider}/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Create a named provider account
         * @description Create one private account or an admin-created org-shared account.
         */
        post: operations["apps_harness_api_provider_accounts_create_provider_account"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/provider-config/accounts/{provider}/{account_id}/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        /**
         * Update a named provider account
         * @description Update an exact visible account after verifying its provider.
         */
        put: operations["apps_harness_api_provider_accounts_update_provider_account"];
        post?: never;
        /**
         * Delete a named provider account
         * @description Delete only the exact account when visible and manageable.
         */
        delete: operations["apps_harness_api_provider_accounts_delete_provider_account"];
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/provider-config/providers/chatgpt/oauth/cancel/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Cancel one pending ChatGPT OAuth flow
         * @description Cancel the caller's explicitly identified OAuth flow.
         */
        post: operations["apps_harness_api_provider_accounts_cancel_chatgpt_oauth"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/provider-config/providers/chatgpt/oauth/start/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Start ChatGPT device OAuth flow
         * @description Start an isolated durable ChatGPT flow for the current user.
         */
        post: operations["apps_harness_api_provider_accounts_start_chatgpt_oauth"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/provider-config/providers/chatgpt/oauth/status/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Poll ChatGPT device OAuth status (single attempt)
         * @description Poll one user's flow once; flow IDs are private to their creator.
         */
        get: operations["apps_harness_api_provider_accounts_poll_chatgpt_oauth_status"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/provider-config/selection/{provider}/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        /**
         * Select the active provider account for this user and organization
         * @description Select one visible account or explicitly select no account.
         */
        put: operations["apps_harness_api_provider_accounts_select_provider_account"];
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/recent-models/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List recently used composer models
         * @description Return the user's recent models (newest first, capped server-side).
         */
        get: operations["apps_harness_api_settings_list_recent_models"];
        /**
         * Record a used composer model
         * @description Upsert one recent-model row (LRU); called after a successful send.
         */
        put: operations["apps_harness_api_settings_save_recent_model"];
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/runners/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List runners
         * @description Return the active organization's runners and the instance runners.
         */
        get: operations["apps_runners_api_runners_list_runners"];
        put?: never;
        /**
         * Register a new runner
         * @description Register a new runner of the active organization (admin role required).
         *
         *     With ``instance`` it is an instance runner serving every organization,
         *     which only instance admins register. The token is shown only once — store
         *     it securely. The response also names the OpenCuria version the runner must
         *     install to match this control plane.
         */
        post: operations["apps_runners_api_runners_create_runner"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/runners/operations/{operation_id}/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Inspect Lifecycle Operation
         * @description Read fresh journal evidence, or explicit unknown when offline.
         */
        get: operations["apps_runners_api_runners_inspect_lifecycle_operation"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/runners/operations/{operation_id}/{action}/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Dispose Lifecycle Operation
         * @description Reconcile, retry safe known failure, or admin acknowledge interruption.
         */
        post: operations["apps_runners_api_runners_dispose_lifecycle_operation"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/runners/{runner_id}/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        post?: never;
        /**
         * Delete a runner that never hosted a workspace
         * @description Delete the runner with its images and revoke its token (admin only).
         *
         *     Refused with 409 once the runner hosted a workspace, since deleting it
         *     would delete those workspaces' chats; rotate its token instead.
         */
        delete: operations["apps_runners_api_runners_delete_runner"];
        options?: never;
        head?: never;
        /**
         * Update runner settings
         * @description Update per-runner QEMU resource defaults and limits (admin only).
         *
         *     ``auto_update`` lets the runner update by itself. ``instance`` hands the
         *     runner to the instance or to the active organization; only instance admins
         *     do that.
         */
        patch: operations["apps_runners_api_runners_update_runner"];
        trace?: never;
    };
    "/api/v1/runners/{runner_id}/metrics/history/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get system metrics history for a runner
         * @description Return historical system metrics for a runner (default: last 24h).
         */
        get: operations["apps_runners_api_runners_get_runner_metrics_history"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/runners/{runner_id}/metrics/latest/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get latest system metrics for a runner
         * @description Return the newest metrics snapshot of a runner, or null before the first.
         */
        get: operations["apps_runners_api_runners_get_runner_metrics_latest"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/runners/{runner_id}/rotate-token/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Replace a runner's API token
         * @description Issue a new token, shown only once; the old token stops working now.
         *
         *     The runner's current connection is closed, so the host stays offline until
         *     it is configured with the new token (admin only).
         */
        post: operations["apps_runners_api_runners_rotate_runner_token"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/runners/{runner_id}/storage/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Runner Storage
         * @description Actual cached runner storage graph, including freshness and unknown sizes.
         */
        get: operations["apps_runners_api_runners_runner_storage"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/runners/{runner_id}/storage/refresh/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Refresh Runner Storage
         * @description Explicitly request a full inventory scan; cached GET never dispatches.
         */
        post: operations["apps_runners_api_runners_refresh_runner_storage"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/runners/{runner_id}/update/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Update a runner to the version of this backend
         * @description Let the runner update itself, always to exactly the backend's version.
         *
         *     Whoever manages the runner may do that. The runner fetches and verifies the
         *     release by itself; workspaces and agents go on. ``update.state`` tells how
         *     it goes. Repeating the call while an update is under way changes nothing.
         */
        post: operations["apps_runners_api_runners_start_runner_update"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/scheduled-tasks/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Scheduled Tasks
         * @description List the caller's scheduled tasks in the organization.
         */
        get: operations["apps_scheduled_tasks_api_list_scheduled_tasks"];
        put?: never;
        /**
         * Create Scheduled Task
         * @description Schedule a prompt in one of the caller's workspaces.
         *
         *     A repeat with the same ``client_message_id`` creates nothing twice; 409
         *     ``message_already_sent`` when the task ran or was deleted since.
         */
        post: operations["apps_scheduled_tasks_api_create_scheduled_task"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/scheduled-tasks/{task_id}/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get Scheduled Task
         * @description Return one of the caller's scheduled tasks.
         */
        get: operations["apps_scheduled_tasks_api_get_scheduled_task"];
        put?: never;
        post?: never;
        /**
         * Delete Scheduled Task
         * @description Delete one of the caller's scheduled tasks; its run history stays.
         */
        delete: operations["apps_scheduled_tasks_api_delete_scheduled_task"];
        options?: never;
        head?: never;
        /**
         * Patch Scheduled Task
         * @description Change one of the caller's scheduled tasks.
         */
        patch: operations["apps_scheduled_tasks_api_patch_scheduled_task"];
        trace?: never;
    };
    "/api/v1/scheduled-tasks/{task_id}/run/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Run Scheduled Task
         * @description Run one of the caller's scheduled tasks now.
         */
        post: operations["apps_scheduled_tasks_api_run_scheduled_task"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/scheduled-tasks/{task_id}/runs/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Scheduled Task Runs
         * @description List the runs of one of the caller's tasks, deleted tasks included.
         */
        get: operations["apps_scheduled_tasks_api_list_scheduled_task_runs"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/skills/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List selectable skills
         * @description Return the skills of the plugins the user can use, by plugin name.
         *
         *     Skills are edited as part of their plugin (``/api/v1/plugins/``).
         */
        get: operations["apps_plugins_api_list_skills"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/subagent-config/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get the org-wide subagent depth config
         * @description Return the org subagent config (defaults when unstored).
         */
        get: operations["apps_harness_api_settings_get_org_subagent_config"];
        /**
         * Save (upsert) the org-wide subagent depth config
         * @description Validate and upsert the org subagent config (organization admins only).
         */
        put: operations["apps_harness_api_settings_save_org_subagent_config"];
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/version/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Version
         * @description Tell clients and installers which version answers them.
         */
        get: operations["config_urls_version"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/voice/config/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Voice Settings Config
         * @description Read org-level speech choices for Settings without requiring a workspace.
         */
        get: operations["apps_harness_api_voice_voice_settings_config"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List workspaces
         * @description Return the caller's workspaces and those shared with them in the org.
         */
        get: operations["apps_runners_api_workspaces_list_workspaces"];
        put?: never;
        /**
         * Create a workspace
         * @description Create a workspace — dispatches async task to a runner.
         */
        post: operations["apps_runners_api_workspaces_create_workspace"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get Workspace
         * @description Return workspace details.
         */
        get: operations["apps_runners_api_workspaces_get_workspace"];
        put?: never;
        post?: never;
        /**
         * Remove a workspace
         * @description Remove a workspace and its container.
         */
        delete: operations["apps_runners_api_workspaces_remove_workspace"];
        options?: never;
        head?: never;
        /**
         * Update a workspace
         * @description Update mutable workspace metadata.
         *
         *     Members who manage a shared workspace change its name, resources and
         *     desktop; only the owner changes sharing, credentials and plugins (403).
         */
        patch: operations["apps_runners_api_workspaces_update_workspace"];
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/desktop/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Start desktop session
         * @description Start a KasmVNC desktop session in a workspace VM.
         */
        post: operations["apps_runners_api_interactive_sessions_start_desktop"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/desktop/clipboard/read/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Read text from desktop clipboard
         * @description Read plain text from the VM desktop clipboard for local copy.
         */
        post: operations["apps_runners_api_interactive_sessions_desktop_clipboard_read"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/desktop/clipboard/write/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Write text into desktop clipboard
         * @description Write plain text from the browser into the VM desktop clipboard.
         */
        post: operations["apps_runners_api_interactive_sessions_desktop_clipboard_write"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/desktop/logins/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List the logins that fit the desktop browser's active tab
         * @description Return the test and website logins for the active tab's origin.
         *
         *     Website logins are named with their user name only: the menu fills them
         *     and never shows or copies their secrets.
         */
        get: operations["apps_harness_api_logins_desktop_logins"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/desktop/logins/fill/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Fill a login into the desktop browser's active tab
         * @description Fill a test or website login while the viewer holds the desktop input.
         *
         *     Agents wait meanwhile and observe nothing of the fill. Nothing is
         *     submitted; the user does that.
         */
        post: operations["apps_harness_api_logins_fill_desktop_login"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/desktop/release-control/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Give desktop control back
         * @description Give the desktop input back to agents (closing the viewer does too).
         */
        post: operations["apps_runners_api_interactive_sessions_release_desktop_control"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/desktop/renew/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Renew existing viewer intent
         * @description Renew only the authenticated tab's existing held lease.
         */
        post: operations["apps_runners_api_interactive_sessions_renew_desktop"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/desktop/status/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get desktop session status
         * @description Check whether a desktop session is active for the workspace.
         */
        get: operations["apps_runners_api_interactive_sessions_desktop_status"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/desktop/stop/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Stop desktop session
         * @description Release the viewer lease. The display stays up if computer-use holds it.
         */
        post: operations["apps_runners_api_interactive_sessions_stop_desktop"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/desktop/take-control/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Take control of the desktop
         * @description Give the viewer's user the desktop input; running agents wait, never stop.
         */
        post: operations["apps_runners_api_interactive_sessions_take_desktop_control"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/desktop/ticket/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Issue a desktop viewer ticket
         * @description Return a short-lived, single-use ticket for the desktop viewer URL.
         */
        post: operations["apps_runners_api_interactive_sessions_issue_desktop_ticket"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/files/content/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Read complete editor text
         * @description Read text through owner-scoped workspace access.
         */
        get: operations["apps_runners_api_git_editor_file_content"];
        /**
         * Save editor text if its revision still matches
         * @description Save complete text through owner-scoped workspace access.
         */
        put: operations["apps_runners_api_git_save_editor_file_content"];
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/files/links/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Sign links to workspace files
         * @description Describe paths and return signed URLs to stream, download or preview them.
         */
        post: operations["apps_workspace_files_api_create_file_links"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/files/uploads/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Sign the upload of one workspace file
         * @description Return a URL that accepts exactly ``size`` bytes for the target file.
         */
        post: operations["apps_workspace_files_api_create_file_upload"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/git/commit-message/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Suggest a commit subject with the small model
         * @description Suggest a commit subject for the staged (else all) changes of one repo.
         *
         *     Requires ``workspaces:git_read`` (reads the diff) and ``harness:run``
         *     (prompts the organization's small model).
         */
        post: operations["apps_harness_api_commit_messages_git_commit_message"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/git/commits/{commit_hash}/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get commit details
         * @description Return full details (message, authors, file changes) for one commit.
         */
        get: operations["apps_runners_api_git_git_commit_details"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/git/file-content/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Read complete text from an index, worktree, or commit
         * @description Read an editor diff side with a token for stale-operation protection.
         */
        get: operations["apps_runners_api_git_git_file_content"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/git/file-link/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Sign a link to a file in a Git worktree, index or commit
         * @description Return one link that streams the file as *revision* has it.
         *
         *     ``revision`` is ``worktree``, ``index``, ``head`` or a commit hash. A
         *     side without the file is a link with ``error="file_not_found"``.
         */
        get: operations["apps_workspace_files_api_create_git_file_link"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/git/history/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get paged commit history for one repo
         * @description Return paged commits (plus has_more cursors) for one repository.
         *
         *     Query params page the history (1..500 / skip>=0); ``branch``
         *     optionally filters to one branch.
         */
        get: operations["apps_runners_api_git_git_history"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/git/operation/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Run a typed Git mutation
         * @description Run one Git mutation with ``workspaces:git_write`` permission.
         *
         *     Commit identity comes from the authenticated account; the schema
         *     accepts only declared mutation fields, never ``author_*`` or free args.
         */
        post: operations["apps_runners_api_git_git_operation"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/git/repo/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get per-repo git snapshot
         * @description Return the full status, branches, remotes and recent history of one repo.
         */
        get: operations["apps_runners_api_git_git_repo"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/git/repos/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List git repositories under /workspace
         * @description Return the discovered repos (id/name/path/branch/head) for a workspace.
         */
        get: operations["apps_runners_api_git_git_repos"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/harness/sessions/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List harness sessions for a workspace
         * @description Return all harness sessions of a workspace (owner-scoped).
         */
        get: operations["apps_harness_api_sessions_list_harness_sessions"];
        put?: never;
        /**
         * Create a harness session and start the first run
         * @description Create a session and dispatch the first prompt as a background run.
         */
        post: operations["apps_harness_api_sessions_create_harness_session"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/image-instances/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Capture an image instance from a workspace
         * @description Capture an image instance from a workspace.
         */
        post: operations["apps_runners_api_images_create_workspace_image_instance"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/plugin-settings/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List the plugin settings of a workspace
         * @description Return the settings of every enabled plugin that has some, with values.
         */
        get: operations["apps_runners_api_workspace_plugins_list_plugin_settings"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/plugin-settings/{plugin_id}/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        /**
         * Set the plugin settings of a workspace
         * @description Store the setting values of a plugin enabled in the workspace.
         */
        put: operations["apps_runners_api_workspace_plugins_update_plugin_settings"];
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/plugin-setups/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List plugin setups of a workspace
         * @description Return the setup state of every enabled plugin that installs software.
         */
        get: operations["apps_runners_api_workspace_plugins_list_plugin_setups"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/plugin-setups/{plugin_id}/run/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Set up a plugin in a workspace again
         * @description Run a plugin's setup script again (it runs in the background).
         */
        post: operations["apps_runners_api_workspace_plugins_rerun_plugin_setup"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/processes/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List background processes
         * @description List background processes, using heartbeat-reconciled DB state by default.
         *
         *     The runner heartbeat updates process state every 15 seconds, so a normal
         *     listing may reflect state up to one heartbeat interval ago. Pass
         *     ``?live=true`` to force a runner reconciliation (for explicit refreshes).
         *     Users see all persistent processes plus running temp processes; finished
         *     temps stay in the DB but are hidden here. Members a workspace is shared
         *     with for previews only see the processes with a preview, without their
         *     commands, pids and logs.
         */
        get: operations["apps_runners_api_processes_list_processes"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/processes/{process_id}/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        post?: never;
        /**
         * Delete a background process
         * @description Delete a background process row (stops it first if running).
         *
         *     ``process_id`` accepts a process UUID or the exact process name.
         *     Temporary processes cannot be deleted by users (400) — stop them
         *     instead; finished temps vanish from the user list while their DB
         *     rows are kept.
         */
        delete: operations["apps_runners_api_processes_delete_process"];
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/processes/{process_id}/restart/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Restart (same row, new log)
         * @description Restart a background process on the same row (stable id, new log).
         *
         *     Reuses the stored command/workdir; ``process_id`` accepts a process
         *     UUID or the exact process name. No request body required.
         *     Temporary processes cannot be restarted by users (400) — they live
         *     only for their agent session.
         */
        post: operations["apps_runners_api_processes_restart_process"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/processes/{process_id}/stop/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Stop a background process
         * @description Stop a background process (SIGTERM, then SIGKILL after grace).
         *
         *     ``process_id`` accepts a process UUID or the exact process name.
         *     Stopping is the only user action allowed on running temp processes;
         *     a stopped temp vanishes from the user list (its DB row is kept).
         */
        post: operations["apps_runners_api_processes_stop_process"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/recreate/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Reset or update a workspace (all workspace-only data is lost)
         * @description Recreate the workspace on its own version (reset) or the latest (update).
         *
         *     The workspace keeps its id, chats, credentials, plugins and schedules.
         *     Requires the delete permission because workspace data is destroyed.
         */
        post: operations["apps_runners_api_workspaces_recreate_workspace"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/resume/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Resume a workspace
         * @description Resume a stopped workspace.
         */
        post: operations["apps_runners_api_workspaces_resume_workspace"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/stop/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Stop a workspace
         * @description Stop a running workspace.
         */
        post: operations["apps_runners_api_workspaces_stop_workspace"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/terminal/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Start interactive terminal
         * @description Start an interactive PTY terminal in a workspace VM.
         *
         *     It belongs to the user: ``terminal:started`` names it, and any connection of
         *     the user goes on with it after ``frontend:terminal_attach``. Without a
         *     connection it ends after 15 minutes.
         */
        post: operations["apps_runners_api_interactive_sessions_start_terminal"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/test-logins/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List the test logins of a workspace's apps
         * @description Return each repository's ``.opencuria/test-logins.json`` with its errors.
         *
         *     Test logins are test data of the user's own app, so their passwords are
         *     part of the answer (to show and copy).
         */
        get: operations["apps_harness_api_logins_workspace_test_logins"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/voice/config/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Voice Config
         * @description Read selected speech providers and safe limits for this workspace owner.
         */
        get: operations["apps_harness_api_voice_voice_config"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/voice/recordings/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Voice Recording
         * @description Persist pointing manifests with the existing workspace-write authority.
         */
        post: operations["apps_harness_api_voice_voice_recording"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/voice/transcribe/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Voice Transcribe
         * @description Transcribe and clean dictation without modifying workspace or chat.
         */
        post: operations["apps_harness_api_voice_voice_transcribe"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
}
export type webhooks = Record<string, never>;
export interface components {
    schemas: {
        /**
         * APIKeyCreateIn
         * @description Request schema for creating a new API key.
         */
        APIKeyCreateIn: {
            /**
             * Expires At
             * @description Optional expiry; None = never expires
             */
            expires_at?: string | null;
            /**
             * Name
             * @description User-defined label for this key
             */
            name: string;
            /**
             * Permissions
             * @description Allowed permission strings. Empty means all currently available permissions.
             */
            permissions?: string[];
        };
        /**
         * APIKeyCreatedOut
         * @description Response schema returned once at key creation, includes the raw token.
         */
        APIKeyCreatedOut: {
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Expires At */
            expires_at: string | null;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Is Active */
            is_active: boolean;
            /**
             * Key
             * @description Full token — shown only once, cannot be retrieved again
             */
            key: string;
            /** Key Prefix */
            key_prefix: string;
            /** Last Used At */
            last_used_at: string | null;
            /** Name */
            name: string;
            /** Permissions */
            permissions: string[];
        };
        /**
         * APIKeyOut
         * @description Response schema for an API key (never includes the raw token).
         */
        APIKeyOut: {
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Expires At */
            expires_at: string | null;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Is Active */
            is_active: boolean;
            /** Key Prefix */
            key_prefix: string;
            /** Last Used At */
            last_used_at: string | null;
            /** Name */
            name: string;
            /** Permissions */
            permissions: string[];
        };
        /**
         * APIKeyPermissionOut
         * @description A permission an API key can be granted, for the key editor.
         */
        APIKeyPermissionOut: {
            /** Description */
            description: string;
            /** Group */
            group: string;
            /** Label */
            label: string;
            /** Value */
            value: string;
        };
        /**
         * APIKeyUpdateIn
         * @description Request schema for updating an API key's permissions.
         */
        APIKeyUpdateIn: {
            /**
             * Permissions
             * @description Allowed permission strings. Empty means all currently available permissions.
             */
            permissions?: string[];
        };
        /**
         * ActivityRegistrationIn
         * @description The shown Live Activity's token handle; empty when none is shown.
         */
        ActivityRegistrationIn: {
            /**
             * Dismissed
             * @default false
             */
            dismissed?: boolean;
            /**
             * Push Handle
             * @default
             */
            push_handle?: string;
            /** Started At */
            started_at?: string | null;
        };
        /**
         * ActivityRowOut
         * @description One run on the Live Activity: running, waiting or checked off.
         */
        ActivityRowOut: {
            /** Finishedat */
            finishedAt: string | null;
            /**
             * Phase
             * @enum {string}
             */
            phase: "running" | "waiting_for_approval" | "waiting_for_input" | "completed" | "error" | "interrupted";
            /** Sessionid */
            sessionId: string;
            /** Startedat */
            startedAt: string | null;
            /** Stepsdone */
            stepsDone: number | null;
            /** Stepstotal */
            stepsTotal: number | null;
            /** Title */
            title: string;
            /** Workspaceid */
            workspaceId: string;
            /** Workspacename */
            workspaceName: string;
        };
        /**
         * ActivitySnapshotOut
         * @description The Live Activity of one installation, as the native widget renders it.
         */
        ActivitySnapshotOut: {
            /** Activecount */
            activeCount: number;
            /** Activities */
            activities: components["schemas"]["ActivityRowOut"][];
            /** Deviceid */
            deviceId: string;
            /** Dismissedat */
            dismissedAt: string | null;
            /** Finishedcount */
            finishedCount: number;
            /** Organizationid */
            organizationId: string;
            /** Staleat */
            staleAt: string | null;
            /** Updatedat */
            updatedAt: string;
        };
        /**
         * AgentConfigIn
         * @description Request schema for one agent config row.
         */
        AgentConfigIn: {
            /** Agent */
            agent: string;
            /**
             * Effort
             * @default
             */
            effort?: string;
            /**
             * Effort Strategy
             * @default fixed
             */
            effort_strategy?: string;
            /**
             * Inherit Model
             * @default false
             */
            inherit_model?: boolean;
            /**
             * Model
             * @default
             */
            model?: string;
        };
        /**
         * AgentConfigOut
         * @description Response schema for one agent config row.
         */
        AgentConfigOut: {
            /** Agent */
            agent: string;
            /** Description */
            description: string;
            /**
             * Effort
             * @default
             */
            effort: string;
            /** @default fixed */
            effort_strategy: components["schemas"]["AgentEffortStrategy"];
            /**
             * Inherit Model
             * @default false
             */
            inherit_model: boolean;
            /**
             * Mode
             * @enum {string}
             */
            mode: "primary" | "subagent";
            /**
             * Model
             * @default
             */
            model: string;
        };
        /**
         * AgentConfigSaveIn
         * @description Bulk save payload for agent configs.
         */
        AgentConfigSaveIn: {
            /**
             * Configs
             * @default []
             */
            configs?: components["schemas"]["AgentConfigIn"][];
        };
        /**
         * AgentEffortStrategy
         * @description How a subagent derives its reasoning effort.
         * @enum {string}
         */
        AgentEffortStrategy: "fixed" | "inherit" | "lowest" | "medium" | "highest";
        /**
         * AppAssetOut
         * @description An asset the bundle references by its Metro hash.
         */
        AppAssetOut: {
            /** Extension */
            extension: string;
            /** Key */
            key: string;
            /** Md5 */
            md5: string;
            /** Sha256 */
            sha256: string;
            /** Size */
            size: number;
        };
        /**
         * AppDetailOut
         * @description An app with all retained versions, newest first.
         */
        AppDetailOut: {
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            latest_version: components["schemas"]["AppVersionOut"] | null;
            /** Name */
            name: string;
            /** Slug */
            slug: string;
            /**
             * Updated At
             * Format: date-time
             */
            updated_at: string;
            /** Versions */
            versions: components["schemas"]["AppVersionOut"][];
            /** Workspace Id */
            workspace_id: string | null;
            /**
             * Workspace Name
             * @default
             */
            workspace_name: string;
        };
        /**
         * AppFileOut
         * @description A downloadable, content-addressed file.
         */
        AppFileOut: {
            /** Md5 */
            md5: string;
            /** Sha256 */
            sha256: string;
            /** Size */
            size: number;
        };
        /**
         * AppGatewaySessionOut
         * @description Lets the user's device route the app's backend requests.
         *
         *     Requests the app sends to ``http://<process>.opencuria.local[:port]/<path>``
         *     go to ``<server><path>/<process>/<port or 80>/<path>`` with ``token`` in
         *     the ``X-OpenCuria-App-Session`` header.
         */
        AppGatewaySessionOut: {
            /** Domain */
            domain: string;
            /**
             * Expires At
             * Format: date-time
             */
            expires_at: string;
            /** Path */
            path: string;
            /** Token */
            token: string;
        };
        /**
         * AppManifestOut
         * @description What a device downloads to install one version on one platform.
         */
        AppManifestOut: {
            /**
             * App Id
             * Format: uuid
             */
            app_id: string;
            /** Assets */
            assets: components["schemas"]["AppAssetOut"][];
            bundle: components["schemas"]["AppFileOut"];
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Expo Config */
            expo_config: {
                [key: string]: unknown;
            };
            icon: components["schemas"]["AppFileOut"] | null;
            /** Name */
            name: string;
            /** Number */
            number: number;
            /**
             * Platform
             * @enum {string}
             */
            platform: "android" | "ios";
            /** Sdk Version */
            sdk_version: string;
            /** Slug */
            slug: string;
            /**
             * Version Id
             * Format: uuid
             */
            version_id: string;
            /** Version Name */
            version_name: string;
        };
        /**
         * AppOut
         * @description An app with its newest version.
         */
        AppOut: {
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            latest_version: components["schemas"]["AppVersionOut"] | null;
            /** Name */
            name: string;
            /** Slug */
            slug: string;
            /**
             * Updated At
             * Format: date-time
             */
            updated_at: string;
            /** Workspace Id */
            workspace_id: string | null;
            /**
             * Workspace Name
             * @default
             */
            workspace_name: string;
        };
        /**
         * AppVersionOut
         * @description One published version.
         */
        AppVersionOut: {
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Icon Sha256 */
            icon_sha256: string | null;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Notes */
            notes: string;
            /** Number */
            number: number;
            /** Platforms */
            platforms: {
                [key: string]: number;
            };
            /** Sdk Version */
            sdk_version: string;
            /** Version Name */
            version_name: string;
        };
        /**
         * AuthProvidersOut
         * @description Supported auth providers for this deployment.
         */
        AuthProvidersOut: {
            /**
             * Email Enabled
             * @description Whether this instance sends email: password reset links and invitations by mail
             * @default false
             */
            email_enabled: boolean;
            /**
             * Password Enabled
             * @default true
             */
            password_enabled: boolean;
            sso: components["schemas"]["SsoProviderOut"];
        };
        /**
         * CapturedImageOut
         * @description A versioned captured image (line) with all of its versions.
         */
        CapturedImageOut: {
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Created By Id */
            created_by_id: number | null;
            /**
             * Guest Os
             * @default linux
             * @enum {string}
             */
            guest_os: "linux" | "windows";
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Latest Id */
            latest_id: string | null;
            /** Latest Version */
            latest_version: number | null;
            /**
             * @default {
             *       "disk_size_gb": 1,
             *       "memory_mb": 1,
             *       "vcpus": 1
             *     }
             */
            minimums: components["schemas"]["ImageMinimumsOut"];
            /** Name */
            name: string;
            /**
             * Runner Id
             * Format: uuid
             */
            runner_id: string;
            /**
             * Runner Online
             * @default false
             */
            runner_online: boolean;
            /** Status */
            status: string;
            /**
             * Total Size Bytes
             * @default 0
             */
            total_size_bytes: number;
            /**
             * Versions
             * @default []
             */
            versions: components["schemas"]["ImageInstanceOut"][];
            /**
             * Workspace Count
             * @default 0
             */
            workspace_count: number;
        };
        /**
         * CapturedImageUpdateIn
         * @description Rename a captured image.
         */
        CapturedImageUpdateIn: {
            /** Name */
            name: string;
        };
        /**
         * ChatGPTOAuthCancelIn
         * @description Exact pending OAuth flow identifier for cancellation.
         */
        ChatGPTOAuthCancelIn: {
            /**
             * Flow Id
             * Format: uuid
             */
            flow_id: string;
        };
        /**
         * ChatGPTOAuthStartIn
         * @description Optional account identity for a new or reconnecting ChatGPT flow.
         */
        ChatGPTOAuthStartIn: {
            /** Account Id */
            account_id?: string | null;
            /**
             * Label
             * @default
             */
            label?: string;
            /** Shared */
            shared?: boolean | null;
        };
        /**
         * ChatGPTOAuthStartOut
         * @description Response for starting the ChatGPT device OAuth flow.
         */
        ChatGPTOAuthStartOut: {
            /** Expires In */
            expires_in: number;
            /** Flow Id */
            flow_id: string;
            /** Interval */
            interval: number;
            /** User Code */
            user_code: string;
            /** Verification Url */
            verification_url: string;
        };
        /**
         * ChatGPTOAuthStatusOut
         * @description Response for polling ChatGPT device OAuth status.
         */
        ChatGPTOAuthStatusOut: {
            /**
             * Account Id
             * @default
             */
            account_id: string;
            /**
             * Status
             * @enum {string}
             */
            status: "pending" | "connected" | "expired" | "denied" | "cancelled";
        };
        /**
         * ComputerUseConfigIn
         * @description Partial update of desktop runtime settings.
         */
        ComputerUseConfigIn: {
            /**
             * Enable Recording
             * @default false
             */
            enable_recording?: boolean;
            /**
             * Max Steps
             * @default 15
             */
            max_steps?: number;
            /**
             * Screenshot Max Dimension
             * @default 2400
             */
            screenshot_max_dimension?: number;
        };
        /**
         * ComputerUseConfigOut
         * @description Effective desktop runtime settings.
         */
        ComputerUseConfigOut: {
            /**
             * Enable Recording
             * @default false
             */
            enable_recording: boolean;
            /**
             * Max Steps
             * @default 15
             */
            max_steps: number;
            /**
             * Screenshot Max Dimension
             * @default 2400
             */
            screenshot_max_dimension: number;
        };
        /**
         * ConnectedAppOut
         * @description An app with access to the user's account through OAuth.
         */
        ConnectedAppOut: {
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /**
             * Host
             * @description Host vouching for the app's name, if any
             */
            host: string | null;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Last Used At */
            last_used_at: string | null;
            /** Name */
            name: string;
        };
        /**
         * ConnectedAppsOut
         * @description The MCP endpoint apps connect to, and the apps connected to it.
         */
        ConnectedAppsOut: {
            /** Apps */
            apps: components["schemas"]["ConnectedAppOut"][];
            /**
             * Mcp Url
             * @description The URL to add in Claude and similar apps
             */
            mcp_url: string;
        };
        /**
         * ConsentDecisionIn
         * @description The user's decision on an authorization request.
         */
        ConsentDecisionIn: {
            /** Approve */
            approve: boolean;
        };
        /**
         * ConsentDecisionOut
         * @description Where the browser goes next: back to the app.
         */
        ConsentDecisionOut: {
            /** Redirect Url */
            redirect_url: string;
        };
        /**
         * ConsentOut
         * @description An authorization request waiting for the user's decision.
         */
        ConsentOut: {
            /**
             * Client Host
             * @description Host of the app's metadata document URL, which vouches for the name; None for apps that registered themselves
             */
            client_host: string | null;
            /**
             * Client Name
             * @description The name the app gives itself
             */
            client_name: string;
            /**
             * Expires At
             * Format: date-time
             */
            expires_at: string;
            /**
             * Loopback Only
             * @description The app only returns to addresses on the user's device
             */
            loopback_only: boolean;
            /**
             * Redirect Host
             * @description Where the app is sent back to
             */
            redirect_host: string;
            /**
             * Request Id
             * Format: uuid
             */
            request_id: string;
            /** Scopes */
            scopes: string[];
        };
        /**
         * CorePluginIn
         * @description Switch a core capability on or off for the organization.
         */
        CorePluginIn: {
            /** Enabled */
            enabled: boolean;
        };
        /**
         * CorePluginOut
         * @description A core capability and whether the organization keeps it on.
         */
        CorePluginOut: {
            /** Description */
            description: string;
            /** Enabled */
            enabled: boolean;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Name */
            name: string;
        };
        /**
         * CredentialCreateIn
         * @description Payload for creating a new credential.
         */
        CredentialCreateIn: {
            /**
             * Name
             * @default
             */
            name?: string;
            /**
             * Organization Credential
             * @default false
             */
            organization_credential?: boolean;
            /**
             * Service Id
             * Format: uuid
             */
            service_id: string;
            /** Value */
            value?: string | null;
            website_login?: components["schemas"]["WebsiteLoginIn"] | null;
        };
        /**
         * CredentialGapOut
         * @description A plugin credential a workspace still lacks (metadata, never secrets).
         */
        CredentialGapOut: {
            /** Credential Type */
            credential_type: string;
            /** Key */
            key: string;
            /** Plugin Id */
            plugin_id: string;
            /** Plugin Name */
            plugin_name: string;
            /** Service Id */
            service_id: string;
            /** Service Name */
            service_name: string;
        };
        /**
         * CredentialOut
         * @description Credential metadata - value is never exposed.
         */
        CredentialOut: {
            /**
             * Allowed Origins
             * @default []
             */
            allowed_origins: string[];
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Created By Id */
            created_by_id: number | null;
            credential_type: components["schemas"]["CredentialType"];
            /** Env Var Name */
            env_var_name: string;
            /** Has Public Key */
            has_public_key: boolean;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Name */
            name: string;
            /**
             * Oauth Connected
             * @default false
             */
            oauth_connected: boolean;
            /** Oauth Expires At */
            oauth_expires_at: string | null;
            /**
             * Oauth Reconnect Required
             * @default false
             */
            oauth_reconnect_required: boolean;
            /**
             * Oauth Status
             * @default
             * @enum {string}
             */
            oauth_status: "connected" | "reconnect_required" | "disconnected" | "";
            /**
             * Scope
             * @enum {string}
             */
            scope: "personal" | "organization";
            /**
             * Service Id
             * Format: uuid
             */
            service_id: string;
            /** Service Name */
            service_name: string;
            /** Service Slug */
            service_slug: string;
            /** Target Path */
            target_path: string;
            /**
             * Updated At
             * Format: date-time
             */
            updated_at: string;
            /**
             * Username
             * @default
             */
            username: string;
        };
        /**
         * CredentialServiceActivationToggleIn
         * @description Request schema for activating/deactivating a credential service for an org.
         */
        CredentialServiceActivationToggleIn: {
            /** Active */
            active: boolean;
        };
        /**
         * CredentialServiceCreateIn
         * @description Payload for creating a credential service.
         */
        CredentialServiceCreateIn: {
            credential_type: components["schemas"]["CredentialType"];
            /**
             * Description
             * @default
             */
            description?: string;
            /**
             * Env Var Name
             * @default
             */
            env_var_name?: string;
            /**
             * Label
             * @default
             */
            label?: string;
            /** Name */
            name: string;
            /**
             * Oauth Server Url
             * @default
             */
            oauth_server_url?: string;
            /**
             * Slug
             * @default
             */
            slug?: string;
            /**
             * Target Path
             * @default
             */
            target_path?: string;
        };
        /**
         * CredentialServiceWithActivationOut
         * @description A credential service with its activation status for an organization.
         */
        CredentialServiceWithActivationOut: {
            credential_type: components["schemas"]["CredentialType"];
            /** Description */
            description: string;
            /** Env Var Name */
            env_var_name: string;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /**
             * Is Active
             * @default false
             */
            is_active: boolean;
            /** Label */
            label: string;
            /** Name */
            name: string;
            /**
             * Oauth Server Url
             * @default
             */
            oauth_server_url: string;
            /** Organization Id */
            organization_id: string | null;
            /** Slug */
            slug: string;
            /** Target Path */
            target_path: string;
        };
        /**
         * CredentialType
         * @description Where a credential is stored and how it may be used.
         * @enum {string}
         */
        CredentialType: "env" | "file" | "ssh_key" | "mcp_oauth" | "provider_secret" | "website_login";
        /**
         * CredentialUpdateIn
         * @description Payload for updating an existing credential.
         */
        CredentialUpdateIn: {
            /** Name */
            name?: string | null;
            /** Value */
            value?: string | null;
            website_login?: components["schemas"]["WebsiteLoginIn"] | null;
        };
        /**
         * CredentialUsageOut
         * @description One use of a website login; never its values.
         */
        CredentialUsageOut: {
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Origin */
            origin: string;
            result: components["schemas"]["CredentialUsageResult"];
            /** User Label */
            user_label: string;
            /** Workspace Name */
            workspace_name: string;
        };
        /**
         * CredentialUsageResult
         * @description What a use of a website login did (never its values).
         * @enum {string}
         */
        CredentialUsageResult: "filled" | "submitted" | "origin_not_allowed" | "no_login_form";
        /**
         * DeletionApprovalOut
         * @description The approved graph of a request; retries add their bookkeeping keys.
         */
        DeletionApprovalOut: {
            /** Blockers */
            blockers: string[];
            counts: components["schemas"]["DeletionCountsOut"];
            /** Edges */
            edges: [
                string,
                string
            ][];
            /** Fingerprint */
            fingerprint: string;
            /** Images */
            images: components["schemas"]["DeletionImageOut"][];
            /** Pins */
            pins: [
                string,
                string
            ][];
            /** Resources */
            resources: components["schemas"]["DeletionResourceOut"][];
            /** Roots */
            roots: string[];
            /** Snapshots */
            snapshots: components["schemas"]["DeletionSnapshotOut"][];
            /** Workspaces */
            workspaces: components["schemas"]["DeletionWorkspaceOut"][];
        } & {
            [key: string]: unknown;
        };
        /**
         * DeletionCountsOut
         * @description How many images and workspaces a deletion removes.
         */
        DeletionCountsOut: {
            /** Images */
            images: number;
            /** Workspaces */
            workspaces: number;
        };
        /**
         * DeletionGraphOut
         * @description Everything a forced deletion would remove, and what blocks it.
         *
         *     ``edges`` are resource dependencies and ``pins`` workspace-to-image
         *     pins, both as key pairs; ``fingerprint`` approves exactly this graph.
         */
        DeletionGraphOut: {
            /** Blockers */
            blockers: string[];
            counts: components["schemas"]["DeletionCountsOut"];
            /** Edges */
            edges: [
                string,
                string
            ][];
            /** Fingerprint */
            fingerprint: string;
            /** Images */
            images: components["schemas"]["DeletionImageOut"][];
            /** Pins */
            pins: [
                string,
                string
            ][];
            /** Resources */
            resources: components["schemas"]["DeletionResourceOut"][];
            /** Roots */
            roots: string[];
            /** Snapshots */
            snapshots: components["schemas"]["DeletionSnapshotOut"][];
            /** Workspaces */
            workspaces: components["schemas"]["DeletionWorkspaceOut"][];
        };
        /**
         * DeletionImageOut
         * @description An image a deletion removes.
         */
        DeletionImageOut: {
            /** Id */
            id: string;
            /** Name */
            name: string;
            /** Owner Id */
            owner_id: string | null;
            /** Owner Label */
            owner_label: string;
            /** Runner Id */
            runner_id: string;
        };
        /**
         * DeletionRequestOut
         * @description A persisted deletion request and the graph it was approved with.
         */
        DeletionRequestOut: {
            approval: components["schemas"]["DeletionApprovalOut"];
            /** Can Cancel */
            can_cancel: boolean;
            /** Children */
            children: {
                [key: string]: string;
            };
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Diagnostic */
            diagnostic: string;
            /** Fingerprint */
            fingerprint: string;
            /** Id */
            id: string;
            /**
             * Mode
             * @enum {string}
             */
            mode: "deferred" | "force";
            /** Phase */
            phase: string;
            /** Released At */
            released_at: string | null;
            /** Target Id */
            target_id: string;
            /**
             * Target Type
             * @enum {string}
             */
            target_type: "image" | "assignment" | "definition" | "captured_image";
            /**
             * Updated At
             * Format: date-time
             */
            updated_at: string;
        };
        /**
         * DeletionResourceOut
         * @description A runner storage resource a deletion removes.
         */
        DeletionResourceOut: {
            /** Aliases */
            aliases: string[];
            /** Image Id */
            image_id: string | null;
            /** Key */
            key: string;
            /** Kind */
            kind: string;
            /** Managed */
            managed: boolean;
            /** Workspace Id */
            workspace_id: string | null;
        };
        /**
         * DeletionSnapshotOut
         * @description The inventory snapshot of a runner the graph was computed from.
         */
        DeletionSnapshotOut: {
            /** Runner Id */
            runner_id: string;
            /** Snapshot Id */
            snapshot_id: number;
        };
        /**
         * DeletionWorkspaceOut
         * @description A workspace a forced deletion removes; only its owner sees the name.
         */
        DeletionWorkspaceOut: {
            /** Id */
            id: string;
            /** Name */
            name: string;
            /** Owner Id */
            owner_id: string | null;
            /** Owner Label */
            owner_label: string;
            /** Runner Id */
            runner_id: string;
        };
        /**
         * DesktopClipboardReadIn
         * @description Optional request options for reading or copying desktop text.
         */
        DesktopClipboardReadIn: {
            /**
             * Copy Selection
             * @default false
             */
            copy_selection?: boolean;
            /**
             * Shift
             * @default false
             */
            shift?: boolean;
        };
        /**
         * DesktopClipboardReadOut
         * @description Response schema for reading plain text from the VM clipboard.
         */
        DesktopClipboardReadOut: {
            /** Text */
            text: string;
        };
        /**
         * DesktopClipboardWriteIn
         * @description Request schema for writing plain text into the VM clipboard.
         */
        DesktopClipboardWriteIn: {
            /** Text */
            text: string;
        };
        /**
         * DesktopControlOut
         * @description Who controls the desktop input after taking it or giving it back.
         */
        DesktopControlOut: {
            /** Own Control */
            own_control: boolean;
            /** User Control */
            user_control: boolean;
        };
        /**
         * DesktopLoginFillIn
         * @description A login to fill into the active tab: one test or one website login.
         */
        DesktopLoginFillIn: {
            /** Credential Id */
            credential_id?: string | null;
            /** Origin */
            origin: string;
            /**
             * Test Login
             * @default
             */
            test_login?: string;
            /**
             * Viewer Client Id
             * Format: uuid
             */
            viewer_client_id: string;
        };
        /**
         * DesktopLoginFillOut
         * @description What filling did; never a value.
         */
        DesktopLoginFillOut: {
            /** Filled */
            filled: string[];
            /** Origin */
            origin: string;
            /**
             * Status
             * @enum {string}
             */
            status: "filled" | "origin_not_allowed" | "no_login_form" | "origin_changed" | "login_not_found" | "browser_unavailable" | "failed";
        };
        /**
         * DesktopLoginsOut
         * @description The logins that fit the active tab of the shared workspace browser.
         */
        DesktopLoginsOut: {
            /** Origin */
            origin: string | null;
            /** Test Logins */
            test_logins: components["schemas"]["TestLoginFileOut"][];
            /** Website Logins */
            website_logins: components["schemas"]["DesktopWebsiteLoginOut"][];
        };
        /**
         * DesktopRenewOut
         * @description Own renewable viewer intent only.
         */
        DesktopRenewOut: {
            /** Epoch */
            epoch: string | null;
            /** Revision */
            revision: number | null;
            /** Viewer Lease State */
            viewer_lease_state: string;
        };
        /**
         * DesktopResource
         * @description Runner-managed display activation policy.
         */
        DesktopResource: {
            /**
             * Activation
             * @default server_start
             * @enum {string}
             */
            activation?: "server_start" | "first_tool";
        };
        /**
         * DesktopResourceDict
         * @description A managed desktop declaration as serialized.
         */
        DesktopResourceDict: {
            /**
             * Activation
             * @enum {string}
             */
            activation: "server_start" | "first_tool";
        };
        /**
         * DesktopStartOut
         * @description Response schema after desktop start is dispatched.
         */
        DesktopStartOut: {
            /**
             * Task Id
             * Format: uuid
             */
            task_id: string;
        };
        /**
         * DesktopStatusOut
         * @description Response schema for desktop session status check.
         */
        DesktopStatusOut: {
            /** Active */
            active: boolean;
            /**
             * Computer Use Active
             * @default false
             */
            computer_use_active: boolean;
            /** Epoch */
            epoch: string | null;
            /**
             * Holder Count
             * @default 0
             */
            holder_count: number;
            /**
             * Mcp Active
             * @default false
             */
            mcp_active: boolean;
            /**
             * Own Control
             * @default false
             */
            own_control: boolean;
            /** Proxy Url */
            proxy_url: string | null;
            /** Revision */
            revision: number | null;
            /**
             * User Control
             * @default false
             */
            user_control: boolean;
            /**
             * Viewer Held
             * @default false
             */
            viewer_held: boolean;
            /**
             * Viewer Lease State
             * @default unknown
             */
            viewer_lease_state: string;
        };
        /**
         * DesktopStopOut
         * @description Response schema after desktop stop is dispatched.
         */
        DesktopStopOut: {
            /**
             * Task Id
             * Format: uuid
             */
            task_id: string;
        };
        /**
         * DesktopTicketOut
         * @description Single-use ticket for opening the desktop viewer (``?ticket=``).
         */
        DesktopTicketOut: {
            /** Expires In */
            expires_in: number;
            /** Ticket */
            ticket: string;
        };
        /**
         * DesktopViewerIn
         * @description The authenticated user's viewer tab.
         */
        DesktopViewerIn: {
            /**
             * Viewer Client Id
             * Format: uuid
             */
            viewer_client_id: string;
        };
        /**
         * DesktopViewerIntentIn
         * @description A tab-local viewer intent, scoped to the authenticated user.
         */
        DesktopViewerIntentIn: {
            /** Intent Revision */
            intent_revision: number;
            /**
             * Viewer Client Id
             * Format: uuid
             */
            viewer_client_id: string;
        };
        /**
         * DesktopWebsiteLoginOut
         * @description A website login the desktop menu fills; its password is never shown.
         */
        DesktopWebsiteLoginOut: {
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Name */
            name: string;
            /** Username */
            username: string;
        };
        /**
         * DeviceOut
         * @description A registered installation and what it opted into.
         */
        DeviceOut: {
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Live Activities Enabled */
            live_activities_enabled: boolean;
            /** Notifications Enabled */
            notifications_enabled: boolean;
        };
        /**
         * DeviceRegistrationIn
         * @description Opt-ins plus this installation's push proxy handle and encryption key.
         */
        DeviceRegistrationIn: {
            /**
             * Activity Auth Secret
             * @default
             */
            activity_auth_secret?: string;
            /**
             * Activity Encryption Key
             * @default
             */
            activity_encryption_key?: string;
            /**
             * Activity Key
             * @default
             */
            activity_key?: string;
            /**
             * Auth Secret
             * @default
             */
            auth_secret?: string;
            /**
             * Encryption Key
             * @default
             */
            encryption_key?: string;
            /**
             * Live Activities Enabled
             * @default false
             */
            live_activities_enabled?: boolean;
            /**
             * Notifications Enabled
             * @default false
             */
            notifications_enabled?: boolean;
            /**
             * Platform
             * @enum {string}
             */
            platform: "ios" | "android";
            /**
             * Push Handle
             * @default
             */
            push_handle?: string;
            /**
             * Remote Start Handle
             * @default
             */
            remote_start_handle?: string;
        };
        /**
         * EditorFileWriteIn
         * @description Complete text and the revision the editor originally read.
         */
        EditorFileWriteIn: {
            /** Content */
            content: string;
            /** Expected Revision */
            expected_revision: string;
            /** Path */
            path: string;
        };
        /**
         * EngineModelOut
         * @description Harness model using the shared picker model shape.
         */
        EngineModelOut: {
            /**
             * Context Length
             * @default 0
             */
            context_length: number;
            /**
             * Default Effort
             * @default
             */
            default_effort: string;
            /** Id */
            id: string;
            /**
             * Max Output Tokens
             * @default 0
             */
            max_output_tokens: number;
            /** Name */
            name: string;
            /**
             * Provider
             * @default
             */
            provider: string;
            /**
             * Reasoning Efforts
             * @default []
             */
            reasoning_efforts: string[];
            /**
             * Supports Tools
             * @default false
             */
            supports_tools: boolean;
        };
        /**
         * ErrorOut
         * @description Standard error response with optional safe dependency-gap details.
         */
        ErrorOut: {
            /**
             * Code
             * @default error
             */
            code: string;
            /** Detail */
            detail: string;
            /** Gaps */
            gaps: components["schemas"]["CredentialGapOut"][] | null;
        };
        /**
         * FileLinkOut
         * @description One path: metadata and API-relative URLs, or an error code.
         *
         *     URLs are relative to the API base URL (``.../api/v1``). ``content_url``
         *     streams the file (supports ``Range``), ``download_url`` forces a
         *     download (folders download as ``.tar.gz``), ``thumbnail_url`` returns a
         *     tiny blurred JPEG of images and videos. Links to a Git index or commit
         *     side name the blob they stream in ``object_id``.
         */
        FileLinkOut: {
            /**
             * Content Url
             * @default
             */
            content_url: string;
            /**
             * Download Url
             * @default
             */
            download_url: string;
            /**
             * Error
             * @default
             */
            error: string;
            /**
             * Kind
             * @default
             */
            kind: string;
            /**
             * Mime Type
             * @default
             */
            mime_type: string;
            /**
             * Modified At
             * @default 0
             */
            modified_at: number;
            /** Name */
            name: string;
            /**
             * Object Id
             * @default
             */
            object_id: string;
            /** Path */
            path: string;
            /**
             * Size
             * @default 0
             */
            size: number;
            /**
             * Thumbnail Url
             * @default
             */
            thumbnail_url: string;
            /**
             * Type
             * @default
             * @enum {string}
             */
            type: "file" | "directory" | "";
        };
        /**
         * FileLinksIn
         * @description Workspace paths to describe and sign links for.
         */
        FileLinksIn: {
            /** Paths */
            paths: string[];
        };
        /**
         * FileLinksOut
         * @description Links in request order; all expire at ``expires_at`` (Unix seconds).
         */
        FileLinksOut: {
            /** Expires At */
            expires_at: number;
            /** Files */
            files: components["schemas"]["FileLinkOut"][];
        };
        /**
         * FileUploadIn
         * @description One file to upload: target directory, name and exact byte count.
         */
        FileUploadIn: {
            /**
             * Conflict
             * @default rename
             * @enum {string}
             */
            conflict?: "rename" | "replace";
            /** Directory */
            directory: string;
            /** Filename */
            filename: string;
            /** Size */
            size: number;
        };
        /**
         * FileUploadOut
         * @description Send the bytes with ``PUT upload_url`` (relative to the API base URL).
         */
        FileUploadOut: {
            /** Expires At */
            expires_at: number;
            /** Max Bytes */
            max_bytes: number;
            /** Upload Url */
            upload_url: string;
        };
        /**
         * GitCommitMessageIn
         * @description Body for POST /git/commit-message/ (small-model commit subject).
         */
        GitCommitMessageIn: {
            /** Repo Path */
            repo_path: string;
        };
        /**
         * GitCommitMessageOut
         * @description Suggested commit subject for the selected repo.
         */
        GitCommitMessageOut: {
            /** Message */
            message: string;
        };
        /**
         * GitHistoryPage
         * @description Raw paging query params of the commit history; GitHistoryQuery checks them.
         */
        GitHistoryPage: {
            /** Branch */
            branch?: string | null;
            /**
             * History Limit
             * @default 50
             */
            history_limit?: number;
            /**
             * History Skip
             * @default 0
             */
            history_skip?: number;
        };
        /**
         * GitOperationIn
         * @description Typed Git mutation request for POST /git/operation/.
         *
         *     ``operation`` is a strict whitelist literal; all other fields are
         *     explicit and individually length-capped. Unknown keys are rejected
         *     (``extra='forbid'``). In particular there is no ``args`` dict and no
         *     ``env`` field. Commit identity (``author_*``) is never accepted from
         *     the client; the service injects it from ``request.user``. The webapp
         *     sends a plain ``message`` (no ``message_b64`` public API).
         */
        GitOperationIn: {
            /** Branch */
            branch?: string | null;
            /** Checkout */
            checkout?: boolean | null;
            /** Commit */
            commit?: string | null;
            /** Expected Head Revision */
            expected_head_revision?: string | null;
            /** Expected Index Revision */
            expected_index_revision?: string | null;
            /** Expected Worktree Revision */
            expected_worktree_revision?: string | null;
            /** Local Name */
            local_name?: string | null;
            /** Message */
            message?: string | null;
            /** New Branch */
            new_branch?: string | null;
            /** Old Branch */
            old_branch?: string | null;
            /** Old Path */
            old_path?: string | null;
            /**
             * Operation
             * @enum {string}
             */
            operation: "stage_patch" | "unstage_patch" | "discard_patch" | "stage" | "unstage" | "discard" | "commit" | "fetch" | "pull" | "push" | "sync" | "checkout_branch" | "checkout_commit" | "checkout_remote_branch" | "create_branch" | "rename_branch" | "delete_branch" | "merge_into_current" | "merge_current_into" | "merge_abort" | "stash_apply" | "stash_pop" | "stash_drop" | "stash_branch";
            /** Patch */
            patch?: string | null;
            /** Path */
            path?: string | null;
            /** Paths */
            paths?: string[] | null;
            /** Remote */
            remote?: string | null;
            /** Remote Ref */
            remote_ref?: string | null;
            /** Repo Path */
            repo_path: string;
            /** Set Upstream */
            set_upstream?: boolean | null;
            /** Start Point */
            start_point?: string | null;
            /** Stash */
            stash?: string | null;
            /** Target */
            target?: string | null;
        };
        /**
         * HarnessConversationOut
         * @description Response schema for org-wide harness conversations.
         */
        HarnessConversationOut: {
            /** Agent Name */
            agent_name: string;
            /**
             * Attention Kind
             * @default
             * @enum {string}
             */
            attention_kind: "permission" | "question" | "both" | "";
            /**
             * Harness Id
             * @default native
             * @enum {string}
             */
            harness_id: "native" | "claude" | "codex";
            /**
             * Last Message At
             * Format: date-time
             */
            last_message_at: string;
            /**
             * Manual Unread
             * @default false
             */
            manual_unread: boolean;
            mode: components["schemas"]["HarnessSessionMode"];
            /**
             * Model
             * @default
             */
            model: string;
            /**
             * Needs Attention
             * @default false
             */
            needs_attention: boolean;
            /**
             * Reasoning Effort
             * @default
             */
            reasoning_effort: string;
            /**
             * Session Id
             * Format: uuid
             */
            session_id: string;
            status: components["schemas"]["HarnessSessionStatus"];
            /** Title */
            title: string;
            /**
             * Unread
             * @default false
             */
            unread: boolean;
            /**
             * Updated At
             * Format: date-time
             */
            updated_at: string;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
            /** Workspace Name */
            workspace_name: string;
        };
        /**
         * HarnessEngineOut
         * @description Public engine availability and connection state.
         */
        HarnessEngineOut: {
            /** Connected */
            connected: boolean;
            /** Default Effort */
            default_effort: string | null;
            /** Default Model */
            default_model: string | null;
            /**
             * Id
             * @enum {string}
             */
            id: "native" | "claude" | "codex";
            /** Modes */
            modes: components["schemas"]["HarnessSessionMode"][];
            /** Name */
            name: string;
        };
        /**
         * HarnessForkIn
         * @description Copy a session through an answer, or all messages when omitted.
         */
        HarnessForkIn: {
            /** Message Id */
            message_id?: string | null;
        };
        /**
         * HarnessMessageEditIn
         * @description Request schema for editing a user message and rerunning.
         *
         *     Without ``skill_ids`` the message keeps the skills it was sent with.
         */
        HarnessMessageEditIn: {
            /**
             * Client Message Id
             * @description The client's own id of the message, unique in the chat. A repeat with the same id gets the answer of the first request and sends nothing twice.
             */
            client_message_id?: string | null;
            /**
             * Mode
             * @default
             */
            mode?: string;
            /**
             * Model
             * @default
             */
            model?: string;
            /** Prompt */
            prompt: string;
            /**
             * Reasoning Effort
             * @default
             */
            reasoning_effort?: string;
            /**
             * Skill Ids
             * @default []
             */
            skill_ids?: string[];
        };
        /**
         * HarnessMessageIn
         * @description Request schema for a follow-up prompt on a session.
         */
        HarnessMessageIn: {
            /**
             * Client Message Id
             * @description The client's own id of the message, unique in the chat. A repeat with the same id gets the answer of the first request and sends nothing twice.
             */
            client_message_id?: string | null;
            /**
             * Mode
             * @default
             */
            mode?: string;
            /**
             * Model
             * @default
             */
            model?: string;
            /** Prompt */
            prompt: string;
            /**
             * Reasoning Effort
             * @default
             */
            reasoning_effort?: string;
            /**
             * Skill Ids
             * @default []
             */
            skill_ids?: string[];
        };
        /**
         * HarnessModeIn
         * @description Request schema for switching a session's plan|build mode.
         */
        HarnessModeIn: {
            /** Mode */
            mode: string;
        };
        /**
         * HarnessPermissionOut
         * @description Response schema for a resolved permission request.
         */
        HarnessPermissionOut: {
            /** Decision */
            decision: string;
            /** Remember */
            remember: string;
            /**
             * Request Id
             * Format: uuid
             */
            request_id: string;
        };
        /**
         * HarnessPermissionResolveIn
         * @description Request schema for resolving a permission request.
         */
        HarnessPermissionResolveIn: {
            /** Response */
            response: string;
        };
        /**
         * HarnessQuestionOut
         * @description Response schema for a resolved question request.
         */
        HarnessQuestionOut: {
            /**
             * Request Id
             * Format: uuid
             */
            request_id: string;
            /**
             * Resumed
             * @default true
             */
            resumed: boolean;
            /** Status */
            status: string;
        };
        /**
         * HarnessQuestionResolveIn
         * @description Request schema for answering a harness question request.
         */
        HarnessQuestionResolveIn: {
            /**
             * Answers
             * @default []
             */
            answers?: (string | string[])[];
            /**
             * Reject
             * @default false
             */
            reject?: boolean;
        };
        /**
         * HarnessScheduledMessageIn
         * @description Request schema for a message sent into the conversation later.
         *
         *     Run options apply when the message starts a new turn; a message arriving
         *     while the agent works steers the running turn instead.
         */
        HarnessScheduledMessageIn: {
            /**
             * Client Message Id
             * @description The client's own id of the message, unique in the chat. A repeat with the same id gets the answer of the first request and sends nothing twice.
             */
            client_message_id?: string | null;
            /**
             * Mode
             * @default
             */
            mode?: string;
            /**
             * Model
             * @default
             */
            model?: string;
            /** Prompt */
            prompt: string;
            /**
             * Reasoning Effort
             * @default
             */
            reasoning_effort?: string;
            /**
             * Send At
             * Format: date-time
             */
            send_at: string;
            /**
             * Skill Ids
             * @default []
             */
            skill_ids?: string[];
        };
        /**
         * HarnessScheduledMessageOut
         * @description A message waiting to be sent into its conversation.
         */
        HarnessScheduledMessageOut: {
            /**
             * Client Message Ids
             * @description Ids under which the messages this one stands for were sent: each the client's own, or for one without that of its queue entry.
             * @default []
             */
            client_message_ids: string[];
            /** Content */
            content: string;
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /**
             * Error
             * @default
             */
            error: string;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /**
             * Send At
             * Format: date-time
             */
            send_at: string;
            /**
             * Session Id
             * Format: uuid
             */
            session_id: string;
            /**
             * Skill Ids
             * @default []
             */
            skill_ids: string[];
            /**
             * Status
             * @enum {string}
             */
            status: "pending" | "sending" | "failed";
        };
        /**
         * HarnessScheduledMessagePatchIn
         * @description Request schema for moving a scheduled message to another time.
         */
        HarnessScheduledMessagePatchIn: {
            /**
             * Send At
             * Format: date-time
             */
            send_at: string;
        };
        /**
         * HarnessSessionCreateIn
         * @description Request schema for starting a harness session.
         */
        HarnessSessionCreateIn: {
            /**
             * Agent Name
             * @default build
             */
            agent_name?: string;
            /**
             * Client Message Id
             * @description The client's own id of the message, unique in the chat. A repeat with the same id gets the answer of the first request and sends nothing twice.
             */
            client_message_id?: string | null;
            /** Connection Id */
            connection_id?: string | null;
            /**
             * Harness Id
             * @default native
             */
            harness_id?: string;
            /**
             * Mode
             * @default build
             */
            mode?: string;
            /**
             * Model
             * @default
             */
            model?: string;
            /** Prompt */
            prompt: string;
            /**
             * Reasoning Effort
             * @default
             */
            reasoning_effort?: string;
            /**
             * Skill Ids
             * @default []
             */
            skill_ids?: string[];
        };
        /**
         * HarnessSessionMode
         * @description Agent execution mode for a harness session.
         * @enum {string}
         */
        HarnessSessionMode: "plan" | "build";
        /**
         * HarnessSessionOut
         * @description Response schema for a harness session.
         */
        HarnessSessionOut: {
            /** Agent Name */
            agent_name: string;
            /**
             * Attention Kind
             * @default
             * @enum {string}
             */
            attention_kind: "permission" | "question" | "both" | "";
            /** Cost */
            cost: number;
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /**
             * Harness Id
             * @default native
             * @enum {string}
             */
            harness_id: "native" | "claude" | "codex";
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /**
             * Manual Unread
             * @default false
             */
            manual_unread: boolean;
            mode: components["schemas"]["HarnessSessionMode"];
            /** Model */
            model: string;
            /**
             * Needs Attention
             * @default false
             */
            needs_attention: boolean;
            /** Parent Id */
            parent_id: string | null;
            /**
             * Reasoning Effort
             * @default
             */
            reasoning_effort: string;
            /**
             * Skill Ids
             * @default []
             */
            skill_ids: string[];
            status: components["schemas"]["HarnessSessionStatus"];
            /**
             * Summary
             * @default
             */
            summary: string;
            /** Title */
            title: string;
            /**
             * Tokens
             * @default {}
             */
            tokens: {
                [key: string]: number;
            };
            /**
             * Unread
             * @default false
             */
            unread: boolean;
            /**
             * Updated At
             * Format: date-time
             */
            updated_at: string;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /**
         * HarnessSessionPatchIn
         * @description Request schema for updating a harness session.
         */
        HarnessSessionPatchIn: {
            /**
             * Title
             * @default
             */
            title?: string;
        };
        /**
         * HarnessSessionStatus
         * @description Lifecycle states of a harness session.
         * @enum {string}
         */
        HarnessSessionStatus: "busy" | "idle";
        /**
         * HarnessSteerIn
         * @description Request schema for a message sent into a running turn.
         */
        HarnessSteerIn: {
            /**
             * Client Message Id
             * @description The client's own id of the message, unique in the chat. A repeat with the same id gets the answer of the first request and sends nothing twice.
             */
            client_message_id?: string | null;
            /** Prompt */
            prompt: string;
            /**
             * Skill Ids
             * @default []
             */
            skill_ids?: string[];
        };
        /**
         * HarnessSteerOut
         * @description A queued (or withdrawn) message addressed to a running turn.
         */
        HarnessSteerOut: {
            /**
             * Client Message Ids
             * @description Ids under which the messages this one stands for were sent: each the client's own, or for one without that of its queue entry.
             * @default []
             */
            client_message_ids: string[];
            /** Content */
            content: string;
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /**
             * Skill Ids
             * @default []
             */
            skill_ids: string[];
        };
        /**
         * HarnessTodoOut
         * @description Response schema for a harness todo.
         */
        HarnessTodoOut: {
            /** Content */
            content: string;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Order */
            order: number;
            /** Priority */
            priority: string;
            status: components["schemas"]["TodoStatus"];
        };
        /**
         * HealthOut
         * @description Liveness answer of the unauthenticated health check.
         */
        HealthOut: {
            /**
             * Status
             * @constant
             */
            status: "ok";
        };
        /**
         * ImageBuildJobCreateIn
         * @description Assign runner + trigger build for an image definition.
         */
        ImageBuildJobCreateIn: {
            /**
             * Activate
             * @default true
             */
            activate?: boolean;
            /**
             * Message
             * @default
             */
            message?: string;
            /**
             * Runner Id
             * Format: uuid
             */
            runner_id: string;
        };
        /**
         * ImageBuildJobListOut
         * @description Lightweight list schema for runner image builds (polling-safe).
         *
         *     Same fields as :class:`ImageBuildJobOut` except the full ``build_log``
         *     is replaced by ``build_log_size`` (characters). The log itself is
         *     fetched on demand via ``GET .../runner-builds/{runner_id}/log/``.
         */
        ImageBuildJobListOut: {
            /**
             * Build Log Size
             * @default 0
             */
            build_log_size: number;
            /** Build Task Id */
            build_task_id: string | null;
            /** Built At */
            built_at: string | null;
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Current Generation Id */
            current_generation_id: string | null;
            /** Deactivated At */
            deactivated_at: string | null;
            /** Delete Confirmed At */
            delete_confirmed_at: string | null;
            /**
             * Delete Last Error
             * @default
             */
            delete_last_error: string;
            /** Delete Requested At */
            delete_requested_at: string | null;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /**
             * Image Definition Id
             * Format: uuid
             */
            image_definition_id: string;
            /** Image Instance Id */
            image_instance_id: string | null;
            /** Pending Generation Id */
            pending_generation_id: string | null;
            /**
             * Runner Id
             * Format: uuid
             */
            runner_id: string;
            /** Status */
            status: string;
            /**
             * Updated At
             * Format: date-time
             */
            updated_at: string;
            /**
             * Versions
             * @default []
             */
            versions: components["schemas"]["ImageInstanceOut"][];
        };
        /**
         * ImageBuildJobOut
         * @description Response schema for runner-specific image build status.
         *
         *     Includes the full ``build_log`` — used only for single-object create /
         *     update responses. List responses use :class:`ImageBuildJobListOut`,
         *     which carries ``build_log_size`` instead and keeps the 3s frontend
         *     polling cheap.
         */
        ImageBuildJobOut: {
            /** Build Log */
            build_log: string;
            /** Build Task Id */
            build_task_id: string | null;
            /** Built At */
            built_at: string | null;
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Current Generation Id */
            current_generation_id: string | null;
            /** Deactivated At */
            deactivated_at: string | null;
            /** Delete Confirmed At */
            delete_confirmed_at: string | null;
            /**
             * Delete Last Error
             * @default
             */
            delete_last_error: string;
            /** Delete Requested At */
            delete_requested_at: string | null;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /**
             * Image Definition Id
             * Format: uuid
             */
            image_definition_id: string;
            /** Image Instance Id */
            image_instance_id: string | null;
            /** Pending Generation Id */
            pending_generation_id: string | null;
            /**
             * Runner Id
             * Format: uuid
             */
            runner_id: string;
            /** Status */
            status: string;
            /**
             * Updated At
             * Format: date-time
             */
            updated_at: string;
        };
        /**
         * ImageBuildJobUpdateIn
         * @description Update runner build lifecycle state via actions.
         */
        ImageBuildJobUpdateIn: {
            /** Action */
            action: string;
            /**
             * Message
             * @default
             */
            message?: string;
        };
        /**
         * ImageDefinitionBuildSummaryOut
         * @description Per-runner build counts shown on collapsed image definition cards.
         */
        ImageDefinitionBuildSummaryOut: {
            /**
             * Active
             * @default 0
             */
            active: number;
            /**
             * Building
             * @default 0
             */
            building: number;
            /**
             * Failed
             * @default 0
             */
            failed: number;
            /**
             * Inactive
             * @default 0
             */
            inactive: number;
            /**
             * Removing
             * @default 0
             */
            removing: number;
        };
        /**
         * ImageDefinitionCreateIn
         * @description Create schema for image definitions.
         */
        ImageDefinitionCreateIn: {
            /**
             * Base Distro
             * @default ubuntu:22.04
             */
            base_distro?: string;
            /**
             * Custom Init Script
             * @default
             */
            custom_init_script?: string;
            /**
             * Description
             * @default
             */
            description?: string;
            /**
             * Env Vars
             * @default {}
             */
            env_vars?: {
                [key: string]: string;
            };
            /**
             * Is Active
             * @default true
             */
            is_active?: boolean;
            /** Name */
            name: string;
            /**
             * Packages
             * @default []
             */
            packages?: string[];
        };
        /**
         * ImageDefinitionDuplicateIn
         * @description Request schema for duplicating an image definition into the org.
         */
        ImageDefinitionDuplicateIn: {
            /** Name */
            name?: string | null;
        };
        /**
         * ImageDefinitionOut
         * @description Response schema for image definitions.
         */
        ImageDefinitionOut: {
            /** Base Distro */
            base_distro: string;
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Created By Id */
            created_by_id: number | null;
            /**
             * Custom Init Script
             * @default
             */
            custom_init_script: string;
            /**
             * Delete Attempt Count
             * @default 0
             */
            delete_attempt_count: number;
            /** Delete Confirmed At */
            delete_confirmed_at: string | null;
            /**
             * Delete Last Error
             * @default
             */
            delete_last_error: string;
            /** Delete Requested At */
            delete_requested_at: string | null;
            /** Delete Started At */
            delete_started_at: string | null;
            /** Description */
            description: string;
            /**
             * Env Vars
             * @default {}
             */
            env_vars: {
                [key: string]: string;
            };
            /**
             * Guest Os
             * @default linux
             * @enum {string}
             */
            guest_os: "linux" | "windows";
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Is Active */
            is_active: boolean;
            /**
             * Is Standard
             * @default false
             */
            is_standard: boolean;
            /**
             * @default {
             *       "disk_size_gb": 1,
             *       "memory_mb": 1,
             *       "vcpus": 1
             *     }
             */
            minimums: components["schemas"]["ImageMinimumsOut"];
            /** Name */
            name: string;
            /** Organization Id */
            organization_id: string | null;
            /**
             * Packages
             * @default []
             */
            packages: string[];
            /**
             * @default {
             *       "active": 0,
             *       "building": 0,
             *       "failed": 0,
             *       "inactive": 0,
             *       "removing": 0
             *     }
             */
            runner_build_summary: components["schemas"]["ImageDefinitionBuildSummaryOut"];
            /**
             * Status
             * @default active
             */
            status: string;
            /**
             * Updated At
             * Format: date-time
             */
            updated_at: string;
        };
        /**
         * ImageDefinitionUpdateIn
         * @description Partial update schema for image definitions.
         */
        ImageDefinitionUpdateIn: {
            /** Base Distro */
            base_distro?: string | null;
            /** Custom Init Script */
            custom_init_script?: string | null;
            /** Description */
            description?: string | null;
            /** Env Vars */
            env_vars?: {
                [key: string]: string;
            } | null;
            /** Is Active */
            is_active?: boolean | null;
            /** Name */
            name?: string | null;
            /** Packages */
            packages?: string[] | null;
        };
        /**
         * ImageDeletionIn
         * @description Preview or request the deletion of an image and its dependents.
         */
        ImageDeletionIn: {
            /**
             * Fingerprint
             * @default
             */
            fingerprint?: string;
            /**
             * Mode
             * @default deferred
             */
            mode?: string;
            /**
             * Target Id
             * Format: uuid
             */
            target_id: string;
            /** Target Type */
            target_type: string;
        };
        /**
         * ImageInstanceCreateIn
         * @description Capture a workspace as a new image or as the next version of one.
         */
        ImageInstanceCreateIn: {
            /** Captured Image Id */
            captured_image_id?: string | null;
            /**
             * Message
             * @default
             */
            message?: string;
            /**
             * Name
             * @default
             */
            name?: string;
        };
        /**
         * ImageInstanceCreateOut
         * @description Response schema after an image capture is dispatched.
         */
        ImageInstanceCreateOut: {
            /**
             * Task Id
             * Format: uuid
             */
            task_id: string;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /**
         * ImageInstanceOut
         * @description Response schema for a concrete image instance (one image version).
         *
         *     ``workspace_count`` is the only usage fact: which workspaces use a
         *     version, and their names, stay private to the workspace owners.
         */
        ImageInstanceOut: {
            /** Build Job Id */
            build_job_id: string | null;
            /** Captured Image Id */
            captured_image_id: string | null;
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Created By Id */
            created_by_id: number | null;
            /** Delete Confirmed At */
            delete_confirmed_at: string | null;
            /**
             * Delete Last Error
             * @default
             */
            delete_last_error: string;
            /** Delete Requested At */
            delete_requested_at: string | null;
            /** Generation */
            generation: number | null;
            /**
             * Guest Os
             * @default linux
             * @enum {string}
             */
            guest_os: "linux" | "windows";
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /**
             * Is Current
             * @default false
             */
            is_current: boolean;
            /**
             * Is Deactivated
             * @default false
             */
            is_deactivated: boolean;
            /**
             * Is Latest
             * @default false
             */
            is_latest: boolean;
            /**
             * Kind
             * @default captured
             * @enum {string}
             */
            kind: "built" | "captured";
            /**
             * Message
             * @default
             */
            message: string;
            /**
             * @default {
             *       "disk_size_gb": 1,
             *       "memory_mb": 1,
             *       "vcpus": 1
             *     }
             */
            minimums: components["schemas"]["ImageMinimumsOut"];
            /** Name */
            name: string;
            /** Retention */
            retention: ("latest" | "kept" | "expires_when_unused") | null;
            /** Revision Id */
            revision_id: string | null;
            /** Runner Ref */
            runner_ref: string;
            /** Size Bytes */
            size_bytes: number | null;
            /** Source Definition Name */
            source_definition_name: string | null;
            /** Source Runner Id */
            source_runner_id: string | null;
            /**
             * Source Runner Online
             * @default false
             */
            source_runner_online: boolean;
            /** Source Workspace Id */
            source_workspace_id: string | null;
            /** Status */
            status: string;
            /** Version */
            version: number | null;
            /**
             * Workspace Count
             * @default 0
             */
            workspace_count: number;
        };
        /**
         * ImageMinimumsOut
         * @description Smallest workspace resources an image supports (its guest OS and disk).
         */
        ImageMinimumsOut: {
            /**
             * Disk Size Gb
             * @default 1
             */
            disk_size_gb: number;
            /**
             * Memory Mb
             * @default 1
             */
            memory_mb: number;
            /**
             * Vcpus
             * @default 1
             */
            vcpus: number;
        };
        /**
         * ImageVersionRefOut
         * @description The image version a workspace is (or is being) based on.
         */
        ImageVersionRefOut: {
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Latest Id */
            latest_id: string | null;
            /** Latest Version */
            latest_version: number | null;
            /** Line Id */
            line_id: string | null;
            /** Line Kind */
            line_kind: ("captured" | "definition") | null;
            /**
             * Message
             * @default
             */
            message: string;
            /** Name */
            name: string;
            /** Status */
            status: string;
            /**
             * Update Available
             * @default false
             */
            update_available: boolean;
            /** Version */
            version: number | null;
        };
        /**
         * InstanceUpdateIn
         * @description What an instance admin may change.
         */
        InstanceUpdateIn: {
            /** Check Enabled */
            check_enabled: boolean;
        };
        /**
         * InstanceUpdateOut
         * @description The version of the installation and the hint at a newer one.
         */
        InstanceUpdateOut: {
            /** Available */
            available: string | null;
            /** Changes Url */
            changes_url: string | null;
            /** Check Enabled */
            check_enabled: boolean;
            /** Checked At */
            checked_at: string | null;
            /** Command */
            command: string | null;
            /** Finishing Runs */
            finishing_runs: number;
            /** Version */
            version: string;
        };
        /**
         * InvitationAcceptedOut
         * @description The organization the signed-in user joined.
         */
        InvitationAcceptedOut: {
            organization: components["schemas"]["UserOrgOut"];
        };
        /**
         * InvitationCreateIn
         * @description Request schema for inviting an email address.
         */
        InvitationCreateIn: {
            /** Email */
            email: string;
            /**
             * Role
             * @default member
             * @enum {string}
             */
            role?: "admin" | "member";
        };
        /**
         * InvitationLinkIn
         * @description The token of an invitation link.
         */
        InvitationLinkIn: {
            /** Token */
            token: string;
        };
        /**
         * InvitationOut
         * @description An open invitation; expired ones stay until renewed or revoked.
         */
        InvitationOut: {
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Email */
            email: string;
            /** Expired */
            expired: boolean;
            /**
             * Expires At
             * Format: date-time
             */
            expires_at: string;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /**
             * Invited By
             * @description Name or email of the inviter
             */
            invited_by: string;
            /**
             * Role
             * @enum {string}
             */
            role: "admin" | "member";
        };
        /**
         * InvitationPreviewOut
         * @description What an invitation link offers, shown before joining.
         */
        InvitationPreviewOut: {
            /**
             * Account Exists
             * @description Whether the invited address has an account to sign in with
             */
            account_exists: boolean;
            /** Email */
            email: string;
            /**
             * Expires At
             * Format: date-time
             */
            expires_at: string;
            /** Invited By */
            invited_by: string;
            /** Organization Name */
            organization_name: string;
            /**
             * Role
             * @enum {string}
             */
            role: "admin" | "member";
        };
        /**
         * InvitationRegisterIn
         * @description Request schema for creating the invited account and joining.
         */
        InvitationRegisterIn: {
            /**
             * First Name
             * @default
             */
            first_name?: string;
            /**
             * Last Name
             * @default
             */
            last_name?: string;
            /** Password */
            password: string;
            /** Token */
            token: string;
        };
        /**
         * IssuedInvitationOut
         * @description An invitation with its new link: shown once, the old link stops working.
         */
        IssuedInvitationOut: {
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Email */
            email: string;
            /**
             * Email Sent
             * @description Whether the link went out by email
             */
            email_sent: boolean;
            /** Expired */
            expired: boolean;
            /**
             * Expires At
             * Format: date-time
             */
            expires_at: string;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /**
             * Invited By
             * @description Name or email of the inviter
             */
            invited_by: string;
            /**
             * Role
             * @enum {string}
             */
            role: "admin" | "member";
            /** Url */
            url: string;
        };
        JsonValue: unknown;
        /**
         * LoginIn
         * @description Request schema for login.
         */
        LoginIn: {
            /** Email */
            email: string;
            /** Password */
            password: string;
        };
        /**
         * LoginSessionOut
         * @description A signed-in device of the user.
         */
        LoginSessionOut: {
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /**
             * Current
             * @description The session of this request
             */
            current: boolean;
            /**
             * Device
             * @description Browser or app and operating system
             */
            device: string;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /**
             * Last Used At
             * Format: date-time
             */
            last_used_at: string;
        };
        /**
         * McpToolPolicy
         * @description Explicit model exposure and managed lifecycle for one MCP server.
         *
         *     ``exposed_tools`` (None: all) limits what the model sees;
         *     ``hidden_tools`` are never shown to it.
         */
        McpToolPolicy: {
            /**
             * Desktop Kind
             * @default mcp
             * @enum {string}
             */
            desktop_kind?: "mcp" | "computeruse";
            /** Desktop Tools */
            desktop_tools?: string[] | null;
            /**
             * Exclusive Input
             * @default false
             */
            exclusive_input?: boolean;
            /** Execution Tools */
            execution_tools?: string[];
            /** Exposed Tools */
            exposed_tools?: string[] | null;
            /** Hidden Tools */
            hidden_tools?: string[];
            /** Internal Tools */
            internal_tools?: string[];
            /** Omit Tools From */
            omit_tools_from?: ("code_mode" | "deferred")[];
            /**
             * On Run End
             * @default
             */
            on_run_end?: string;
            /**
             * Shared Browser
             * @default false
             */
            shared_browser?: boolean;
        };
        /**
         * McpToolPolicyOut
         * @description An MCP server's tool policy as returned: every field present.
         */
        McpToolPolicyOut: {
            /**
             * Desktop Kind
             * @default mcp
             * @enum {string}
             */
            desktop_kind: "mcp" | "computeruse";
            /** Desktop Tools */
            desktop_tools: string[] | null;
            /**
             * Exclusive Input
             * @default false
             */
            exclusive_input: boolean;
            /** Execution Tools */
            execution_tools: string[];
            /** Exposed Tools */
            exposed_tools: string[] | null;
            /** Hidden Tools */
            hidden_tools: string[];
            /** Internal Tools */
            internal_tools: string[];
            /** Omit Tools From */
            omit_tools_from: ("code_mode" | "deferred")[];
            /**
             * On Run End
             * @default
             */
            on_run_end: string;
            /**
             * Shared Browser
             * @default false
             */
            shared_browser: boolean;
        };
        /**
         * MemberOut
         * @description A member of an organization, as its admins see them.
         */
        MemberOut: {
            /** Email */
            email: string;
            /** First Name */
            first_name: string;
            /**
             * Has Password
             * @description Whether the account signs in with a password (not SSO only)
             */
            has_password: boolean;
            /**
             * Is Active
             * @description False: the account is deactivated
             */
            is_active: boolean;
            /**
             * Joined At
             * Format: date-time
             */
            joined_at: string;
            /** Last Name */
            last_name: string;
            /**
             * Role
             * @enum {string}
             */
            role: "admin" | "member";
            /** User Id */
            user_id: number;
        };
        /**
         * MemberRoleIn
         * @description Request schema for changing another member's role.
         */
        MemberRoleIn: {
            /**
             * Role
             * @enum {string}
             */
            role: "admin" | "member";
        };
        /**
         * NewCredentialServiceIn
         * @description A secret service created with the plugin (personal or organization).
         */
        NewCredentialServiceIn: {
            /**
             * Env Var Name
             * @default
             */
            env_var_name?: string;
            /** Name */
            name: string;
        };
        /**
         * OAuthConnectIn
         * @description Start an independent OAuth account or reconnect a credential.
         */
        OAuthConnectIn: {
            /**
             * Name
             * @default
             */
            name?: string;
            /**
             * Organization Credential
             * @default false
             */
            organization_credential?: boolean;
        };
        /**
         * OAuthConnectOut
         * @description Where the browser authorizes a started MCP OAuth flow.
         */
        OAuthConnectOut: {
            /** Authorization Url */
            authorization_url: string;
            /**
             * Status
             * @default pending
             * @constant
             */
            status: "pending";
        };
        /**
         * OAuthErrorOut
         * @description Why an OAuth request was refused (``{detail, code}``).
         */
        OAuthErrorOut: {
            /** Code */
            code: string;
            /** Detail */
            detail: string;
        };
        /**
         * OperationReconciledOut
         * @description The operation took the journal's exact terminal outcome.
         */
        OperationReconciledOut: {
            /** Operation Id */
            operation_id: string;
            /**
             * Reconciled
             * @constant
             */
            reconciled: true;
        };
        /**
         * OperationReleasedOut
         * @description The operation was released; its resources were kept.
         */
        OperationReleasedOut: {
            /** Operation Id */
            operation_id: string;
            /**
             * Released
             * @constant
             */
            released: true;
            /**
             * Resources Preserved
             * @constant
             */
            resources_preserved: true;
        };
        /**
         * OperationRetriedOut
         * @description A new attempt of the operation was queued.
         */
        OperationRetriedOut: {
            /** Operation Id */
            operation_id: string;
            /** Previous Operation Id */
            previous_operation_id: string;
        };
        /**
         * OperationSummaryOut
         * @description A lifecycle operation, its runner journal evidence and the next steps.
         */
        OperationSummaryOut: {
            /** Attempt */
            attempt: number;
            /** Diagnostic */
            diagnostic: string;
            /** Evidence */
            evidence: {
                [key: string]: unknown;
            };
            /** Intervention Required */
            intervention_required: boolean;
            /** Operation Id */
            operation_id: string;
            /** Permitted Actions */
            permitted_actions: ("reconcile" | "retry" | "acknowledge_interrupted")[];
            /** Phase */
            phase: string;
            /** Review Message */
            review_message: string;
            /** Runner Id */
            runner_id: string;
            /** Status */
            status: string;
            /** Target */
            target: string;
            /** Task Type */
            task_type: string;
        };
        /**
         * OrganizationCreateIn
         * @description Request schema for creating an organization.
         */
        OrganizationCreateIn: {
            /** Name */
            name: string;
        };
        /**
         * OrganizationOut
         * @description Response schema for an organization.
         */
        OrganizationOut: {
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /**
             * Image Versions To Keep
             * @default 2
             */
            image_versions_to_keep: number;
            /** Name */
            name: string;
            /** Role */
            role: string;
            /** Slug */
            slug: string;
            /** Workspace Auto Stop Timeout Minutes */
            workspace_auto_stop_timeout_minutes: number | null;
        };
        /**
         * OrganizationWorkspacePolicyUpdateIn
         * @description Partial update of org workspace policy; omitted fields stay unchanged.
         */
        OrganizationWorkspacePolicyUpdateIn: {
            /** Image Versions To Keep */
            image_versions_to_keep?: number | null;
            /** Workspace Auto Stop Timeout Minutes */
            workspace_auto_stop_timeout_minutes?: number | null;
        };
        /**
         * PasswordChangeIn
         * @description Request schema for changing one's own password.
         */
        PasswordChangeIn: {
            /** Current Password */
            current_password: string;
            /** New Password */
            new_password: string;
        };
        /**
         * PasswordForgotIn
         * @description Request schema for asking for a password reset link by email.
         */
        PasswordForgotIn: {
            /** Email */
            email: string;
        };
        /**
         * PasswordResetIn
         * @description Request schema for setting a new password through a reset link.
         */
        PasswordResetIn: {
            /** New Password */
            new_password: string;
            /** Token */
            token: string;
        };
        /**
         * PasswordResetLinkIn
         * @description A password reset link's token, to check before choosing a password.
         */
        PasswordResetLinkIn: {
            /** Token */
            token: string;
        };
        /**
         * PasswordResetLinkOut
         * @description A link that lets a member set a new password, shown to the admin once.
         */
        PasswordResetLinkOut: {
            /**
             * Expires At
             * Format: date-time
             */
            expires_at: string;
            /** Url */
            url: string;
        };
        /**
         * PasswordResetOut
         * @description The account a password reset link is for.
         */
        PasswordResetOut: {
            /** Email */
            email: string;
        };
        /**
         * PluginActivationIn
         * @description Toggle org-wide activation of a plugin.
         */
        PluginActivationIn: {
            /** Active */
            active: boolean;
        };
        /**
         * PluginCreateIn
         * @description Payload for creating a personal or organization plugin.
         *
         *     ``icon`` names an icon the registry import stored; ``registry_*`` and the
         *     links record which MCP Registry entry the plugin was made from.
         */
        PluginCreateIn: {
            /**
             * Category
             * @default
             * @enum {string}
             */
            category?: "" | "development" | "productivity" | "documents" | "design" | "data" | "monitoring" | "security" | "testing" | "communication" | "other";
            /**
             * Credential Requirements
             * @default []
             */
            credential_requirements?: components["schemas"]["PluginCredentialRequirementIn"][];
            /**
             * Description
             * @default
             */
            description?: string;
            /**
             * Enabled
             * @default true
             */
            enabled?: boolean;
            /** Icon */
            icon?: string | null;
            /**
             * Mcp Servers
             * @default []
             */
            mcp_servers?: components["schemas"]["PluginMcpServerIn"][];
            /** Name */
            name: string;
            /**
             * Published
             * @default true
             */
            published?: boolean;
            /**
             * Registry Name
             * @default
             */
            registry_name?: string;
            /**
             * Registry Version
             * @default
             */
            registry_version?: string;
            /**
             * Repository Url
             * @default
             */
            repository_url?: string;
            /**
             * Scope
             * @default personal
             * @enum {string}
             */
            scope?: "personal" | "organization";
            /**
             * Settings
             * @default []
             */
            settings?: components["schemas"]["PluginSettingIn"][];
            /**
             * Setup Script Linux
             * @default
             */
            setup_script_linux?: string;
            /**
             * Setup Script Windows
             * @default
             */
            setup_script_windows?: string;
            /**
             * Setup Timeout Seconds
             * @default 900
             */
            setup_timeout_seconds?: number;
            /**
             * Skills
             * @default []
             */
            skills?: components["schemas"]["PluginSkillIn"][];
            /**
             * Slug
             * @default
             */
            slug?: string;
            /**
             * Website Url
             * @default
             */
            website_url?: string;
        };
        /**
         * PluginCredentialRequirementIn
         * @description A credential service the plugin needs, optionally with its credential.
         *
         *     Name an existing service (``service_id``) or create one
         *     (``new_service``). ``credential_id`` links the credential the plugin
         *     always uses; ``value`` stores a new credential and links it instead
         *     (existing credentials never change). Without either, each workspace
         *     attaches its own credential of the service.
         */
        PluginCredentialRequirementIn: {
            /** Credential Id */
            credential_id?: string | null;
            /**
             * Description
             * @default
             */
            description?: string;
            /** Key */
            key: string;
            new_service?: components["schemas"]["NewCredentialServiceIn"] | null;
            /**
             * Required
             * @default true
             */
            required?: boolean;
            /** Service Id */
            service_id?: string | null;
            /** Value */
            value?: string | null;
        };
        /**
         * PluginCredentialRequirementOut
         * @description A plugin-wide credential requirement (no secret values).
         */
        PluginCredentialRequirementOut: {
            /** Credential Id */
            credential_id: string | null;
            /**
             * Credential Name
             * @default
             */
            credential_name: string;
            /**
             * Credential Scope
             * @default
             * @enum {string}
             */
            credential_scope: "personal" | "organization" | "";
            credential_type: components["schemas"]["CredentialType"];
            /** Description */
            description: string;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Key */
            key: string;
            /** Required */
            required: boolean;
            /**
             * Service Id
             * Format: uuid
             */
            service_id: string;
            /** Service Name */
            service_name: string;
            /** Service Slug */
            service_slug: string;
        };
        /**
         * PluginImportIn
         * @description A Claude Code plugin on GitHub: its folder link or ``owner/repo/name``.
         */
        PluginImportIn: {
            /** Source */
            source: string;
        };
        /**
         * PluginImportOut
         * @description Editor values from a Claude Code plugin; nothing is saved yet.
         *
         *     ``mcp_config`` is an ``mcpServers`` JSON (secrets the user gives are
         *     ``${NAME}``, settings ``{{setting.KEY}}``). ``notices`` name what was
         *     converted or left out.
         */
        PluginImportOut: {
            /**
             * Category
             * @default
             * @enum {string}
             */
            category: "" | "development" | "productivity" | "documents" | "design" | "data" | "monitoring" | "security" | "testing" | "communication" | "other";
            /**
             * Description
             * @default
             */
            description: string;
            /**
             * Mcp Config
             * @default {}
             */
            mcp_config: {
                [key: string]: components["schemas"]["JsonValue"];
            };
            /** Name */
            name: string;
            /**
             * Notices
             * @default []
             */
            notices: string[];
            /**
             * Repository Url
             * @default
             */
            repository_url: string;
            /**
             * Settings
             * @default []
             */
            settings: components["schemas"]["PluginSettingOut"][];
            /**
             * Setup Script Linux
             * @default
             */
            setup_script_linux: string;
            /**
             * Skills
             * @default []
             */
            skills: components["schemas"]["SkillDraftOut"][];
            /**
             * Website Url
             * @default
             */
            website_url: string;
        };
        /**
         * PluginMcpServerIn
         * @description Nested MCP server definition for plugin create/replace.
         *
         *     ``command`` may be a whole command line (``npx -y @acme/mcp``) when
         *     ``args`` is empty. Secret values are referenced as
         *     ``{{credential.KEY}}`` of a credential requirement. Timeouts are not
         *     configurable.
         */
        PluginMcpServerIn: {
            /**
             * Args
             * @default []
             */
            args?: string[];
            /**
             * Auth Type
             * @default none
             */
            auth_type?: string;
            /**
             * Command
             * @default
             */
            command?: string;
            /**
             * Cwd
             * @default /workspace
             */
            cwd?: string;
            /**
             * Env
             * @default {}
             */
            env?: {
                [key: string]: string;
            };
            /**
             * Headers
             * @default {}
             */
            headers?: {
                [key: string]: string;
            };
            /** Id */
            id?: string | null;
            /** Name */
            name: string;
            /**
             * Oauth Requirement Key
             * @default
             */
            oauth_requirement_key?: string;
            resources?: components["schemas"]["PluginResources"];
            runtime_artifact?: components["schemas"]["RuntimeArtifact"] | null;
            /**
             * Slug
             * @default
             */
            slug?: string;
            tool_policy?: components["schemas"]["McpToolPolicy"];
            /**
             * Transport
             * @default stdio
             */
            transport?: string;
            /**
             * Url
             * @default
             */
            url?: string;
        };
        /**
         * PluginMcpServerOut
         * @description An MCP server definition.
         */
        PluginMcpServerOut: {
            /** Args */
            args: string[];
            /**
             * Auth Type
             * @default none
             */
            auth_type: string;
            /** Command */
            command: string;
            /** Cwd */
            cwd: string;
            /** Env */
            env: {
                [key: string]: string;
            };
            /** Headers */
            headers: {
                [key: string]: string;
            };
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Name */
            name: string;
            /**
             * Oauth Requirement Key
             * @default
             */
            oauth_requirement_key: string;
            resources: components["schemas"]["PluginResourcesOut"];
            runtime_artifact: components["schemas"]["RuntimeArtifact"] | null;
            /** Slug */
            slug: string;
            tool_policy: components["schemas"]["McpToolPolicyOut"];
            transport: components["schemas"]["PluginTransport"];
            /** Url */
            url: string;
        };
        /**
         * PluginOut
         * @description A plugin with nested components and availability.
         *
         *     ``origin``: ``catalog`` (integrations OpenCuria curates),
         *     ``organization`` or ``personal``; core plugins are not listed.
         *     ``scope`` says who manages it (``builtin``: OpenCuria).
         *     ``available``: can be enabled in the caller's workspaces (personal
         *     plugins always; others once released for the organization).
         *     ``editable``: the caller may change or delete it. ``icon_url`` is
         *     relative to the API base URL and public. ``has_setup``: the plugin
         *     installs software into workspaces (members do not get the scripts).
         */
        PluginOut: {
            /**
             * Available
             * @default false
             */
            available: boolean;
            /**
             * Category
             * @default
             * @enum {string}
             */
            category: "" | "development" | "productivity" | "documents" | "design" | "data" | "monitoring" | "security" | "testing" | "communication" | "other";
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /**
             * Credential Requirements
             * @default []
             */
            credential_requirements: components["schemas"]["PluginCredentialRequirementOut"][];
            /** Description */
            description: string;
            /**
             * Editable
             * @default false
             */
            editable: boolean;
            /** Enabled */
            enabled: boolean;
            /**
             * Has Setup
             * @default false
             */
            has_setup: boolean;
            /** Icon Url */
            icon_url: string | null;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /**
             * Is Global
             * @default false
             */
            is_global: boolean;
            /**
             * Mcp Servers
             * @default []
             */
            mcp_servers: components["schemas"]["PluginMcpServerOut"][];
            /** Name */
            name: string;
            /**
             * Org Enabled
             * @default false
             */
            org_enabled: boolean;
            /** Organization Id */
            organization_id: string | null;
            /**
             * Origin
             * @default catalog
             * @enum {string}
             */
            origin: "core" | "catalog" | "organization" | "personal";
            /** Published */
            published: boolean;
            /**
             * Registry Name
             * @default
             */
            registry_name: string;
            /**
             * Registry Version
             * @default
             */
            registry_version: string;
            /**
             * Repository Url
             * @default
             */
            repository_url: string;
            /**
             * Scope
             * @default builtin
             * @enum {string}
             */
            scope: "personal" | "organization" | "builtin";
            /**
             * Settings
             * @default []
             */
            settings: components["schemas"]["PluginSettingOut"][];
            /**
             * Setup Script Linux
             * @default
             */
            setup_script_linux: string;
            /**
             * Setup Script Windows
             * @default
             */
            setup_script_windows: string;
            /**
             * Setup Timeout Seconds
             * @default 900
             */
            setup_timeout_seconds: number;
            /**
             * Skills
             * @default []
             */
            skills: components["schemas"]["PluginSkillOut"][];
            /** Slug */
            slug: string;
            /**
             * Updated At
             * Format: date-time
             */
            updated_at: string;
            /**
             * Website Url
             * @default
             */
            website_url: string;
        };
        /**
         * PluginResources
         * @description Declared runtime resources; omission means no managed desktop.
         */
        PluginResources: {
            desktop?: components["schemas"]["DesktopResource"] | null;
        };
        /**
         * PluginResourcesDict
         * @description Declared runtime resources as serialized; ``desktop`` only when declared.
         */
        PluginResourcesDict: {
            desktop?: components["schemas"]["DesktopResourceDict"];
        };
        PluginResourcesOut: components["schemas"]["PluginResourcesDict"];
        /**
         * PluginSettingIn
         * @description A typed, non-secret setting of a plugin (never a secret).
         *
         *     MCP servers reference it as ``{{setting.KEY}}``; setup scripts get
         *     ``OPENCURIA_SETTING_<KEY>``. ``options`` lists the choices of a select.
         */
        PluginSettingIn: {
            /**
             * Default
             * @default
             */
            default?: string;
            /**
             * Description
             * @default
             */
            description?: string;
            /** Key */
            key: string;
            /**
             * Label
             * @default
             */
            label?: string;
            /**
             * Options
             * @default []
             */
            options?: string[];
            /**
             * Required
             * @default false
             */
            required?: boolean;
            /**
             * Type
             * @default text
             * @enum {string}
             */
            type?: "text" | "url" | "number" | "boolean" | "select";
        };
        /**
         * PluginSettingOut
         * @description A setting of a plugin.
         */
        PluginSettingOut: {
            /**
             * Default
             * @default
             */
            default: string;
            /**
             * Description
             * @default
             */
            description: string;
            /** Key */
            key: string;
            /** Label */
            label: string;
            /**
             * Options
             * @default []
             */
            options: string[];
            /**
             * Required
             * @default false
             */
            required: boolean;
            /**
             * Type
             * @default text
             * @enum {string}
             */
            type: "text" | "url" | "number" | "boolean" | "select";
        };
        /**
         * PluginSkillFileIn
         * @description A supporting file of a skill folder: its path and stored content hash.
         *
         *     Upload the bytes first (``POST /plugins/skills/files/``) or keep the
         *     hash of a stored file; ``executable`` marks scripts.
         */
        PluginSkillFileIn: {
            /**
             * Executable
             * @default false
             */
            executable?: boolean;
            /** Path */
            path: string;
            /** Sha256 */
            sha256: string;
        };
        /**
         * PluginSkillFileOut
         * @description A supporting file of a skill folder (without its bytes).
         */
        PluginSkillFileOut: {
            /**
             * Executable
             * @default false
             */
            executable: boolean;
            /** Path */
            path: string;
            /** Sha256 */
            sha256: string;
            /** Size */
            size: number;
        };
        /**
         * PluginSkillIn
         * @description Nested skill definition for plugin create/replace.
         *
         *     ``id`` keeps an existing skill (and chat selections of it) across
         *     renames. A body starting with SKILL.md frontmatter may fill an empty
         *     name, description and the other frontmatter fields. Omitted (null)
         *     ``files`` and frontmatter fields keep what an existing skill has;
         *     ``files: []`` removes its files.
         */
        PluginSkillIn: {
            /** Allowed Tools */
            allowed_tools?: string | null;
            /** Body */
            body: string;
            /** Compatibility */
            compatibility?: string | null;
            /**
             * Description
             * @default
             */
            description?: string;
            /** Files */
            files?: components["schemas"]["PluginSkillFileIn"][] | null;
            /** Id */
            id?: string | null;
            /** License */
            license?: string | null;
            /** Metadata */
            metadata?: {
                [key: string]: string;
            } | null;
            /**
             * Name
             * @default
             */
            name?: string;
            /**
             * Position
             * @default 0
             */
            position?: number;
            /**
             * Slug
             * @default
             */
            slug?: string;
            /** Source Url */
            source_url?: string | null;
        };
        /**
         * PluginSkillOut
         * @description A skill of a plugin: SKILL.md fields and its supporting files.
         *
         *     ``allowed_tools`` is informational: OpenCuria's permission gates decide
         *     what the agent may run. ``source_url`` names where it was imported from.
         */
        PluginSkillOut: {
            /**
             * Allowed Tools
             * @default
             */
            allowed_tools: string;
            /** Body */
            body: string;
            /**
             * Compatibility
             * @default
             */
            compatibility: string;
            /**
             * Description
             * @default
             */
            description: string;
            /**
             * Files
             * @default []
             */
            files: components["schemas"]["PluginSkillFileOut"][];
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /**
             * License
             * @default
             */
            license: string;
            /**
             * Metadata
             * @default {}
             */
            metadata: {
                [key: string]: string;
            };
            /** Name */
            name: string;
            /** Position */
            position: number;
            /** Slug */
            slug: string;
            /**
             * Source Url
             * @default
             */
            source_url: string;
        };
        /**
         * PluginTransport
         * @description Supported MCP transports for a plugin MCP server.
         *
         *     ``builtin`` is reserved for plugins OpenCuria ships (OpenCuria Control,
         *     Apps): OpenCuria's own MCP server, served in-process to the workspace
         *     agent.
         * @enum {string}
         */
        PluginTransport: "stdio" | "streamable_http" | "sse" | "builtin";
        /**
         * PluginUpdateIn
         * @description Payload for replacing plugin metadata + full component lists.
         *
         *     Omitted fields stay; an empty ``icon`` removes the icon.
         */
        PluginUpdateIn: {
            /** Category */
            category?: ("" | "development" | "productivity" | "documents" | "design" | "data" | "monitoring" | "security" | "testing" | "communication" | "other") | null;
            /** Credential Requirements */
            credential_requirements?: components["schemas"]["PluginCredentialRequirementIn"][] | null;
            /** Description */
            description?: string | null;
            /** Enabled */
            enabled?: boolean | null;
            /** Icon */
            icon?: string | null;
            /** Mcp Servers */
            mcp_servers?: components["schemas"]["PluginMcpServerIn"][] | null;
            /** Name */
            name?: string | null;
            /** Published */
            published?: boolean | null;
            /** Registry Name */
            registry_name?: string | null;
            /** Registry Version */
            registry_version?: string | null;
            /** Repository Url */
            repository_url?: string | null;
            /** Settings */
            settings?: components["schemas"]["PluginSettingIn"][] | null;
            /** Setup Script Linux */
            setup_script_linux?: string | null;
            /** Setup Script Windows */
            setup_script_windows?: string | null;
            /** Setup Timeout Seconds */
            setup_timeout_seconds?: number | null;
            /** Skills */
            skills?: components["schemas"]["PluginSkillIn"][] | null;
            /** Slug */
            slug?: string | null;
            /** Website Url */
            website_url?: string | null;
        };
        /**
         * PreviewEntryIn
         * @description The page of the preview to land on.
         */
        PreviewEntryIn: {
            /**
             * Path
             * @default /
             */
            path?: string;
        };
        /**
         * PreviewEntryOut
         * @description A single-use URL that logs the browser into the preview.
         */
        PreviewEntryOut: {
            /** Expires In */
            expires_in: number;
            /** Url */
            url: string;
        };
        /**
         * PreviewOpenIn
         * @description The persistent process whose preview to open.
         */
        PreviewOpenIn: {
            /** Process */
            process: string;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /**
         * PreviewOut
         * @description A process's preview; its URL needs the owner's login.
         */
        PreviewOut: {
            /** Key */
            key: string;
            /**
             * Process Id
             * Format: uuid
             */
            process_id: string;
            /** Process Name */
            process_name: string;
            /** Url */
            url: string;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /**
         * PreviewTestLoginsQuery
         * @description The workspace port of the preview page whose test logins to list.
         */
        PreviewTestLoginsQuery: {
            /** Port */
            port: number;
        };
        /**
         * ProcessKind
         * @description Persistence scope of a workspace background process.
         * @enum {string}
         */
        ProcessKind: "persistent" | "temp";
        /**
         * ProcessOut
         * @description Response schema for a workspace background process.
         */
        ProcessOut: {
            /** Command */
            command: string;
            /** Ended At */
            ended_at: string | null;
            /** Exit Code */
            exit_code: number | null;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** @default persistent */
            kind: components["schemas"]["ProcessKind"];
            /**
             * Log Path
             * @default
             */
            log_path: string;
            /** Name */
            name: string;
            /** Pid */
            pid: number | null;
            /** Preview Url */
            preview_url: string | null;
            /**
             * Run Count
             * @default 0
             */
            run_count: number;
            /**
             * Started At
             * Format: date-time
             */
            started_at: string;
            status: components["schemas"]["ProcessStatus"];
            /**
             * Updated At
             * Format: date-time
             */
            updated_at: string;
            /** Workdir */
            workdir: string;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /**
         * ProcessStatus
         * @description Lifecycle status of a workspace background process.
         * @enum {string}
         */
        ProcessStatus: "running" | "exited" | "killed" | "failed";
        /**
         * ProfileUpdateIn
         * @description Request schema for renaming oneself; omitted names stay.
         */
        ProfileUpdateIn: {
            /** First Name */
            first_name?: string | null;
            /** Last Name */
            last_name?: string | null;
        };
        /**
         * ProviderAccountIn
         * @description Create/update payload for a named provider account.
         */
        ProviderAccountIn: {
            /**
             * Access Key Id
             * @default
             */
            access_key_id?: string;
            /**
             * Api Key
             * @default
             */
            api_key?: string;
            /**
             * Auth Method
             * @default
             */
            auth_method?: string;
            /**
             * Auth Type
             * @default api_token
             */
            auth_type?: string;
            /**
             * Base Url
             * @default
             */
            base_url?: string;
            /**
             * Bearer Token
             * @default
             */
            bearer_token?: string;
            /**
             * Label
             * @default
             */
            label?: string;
            /**
             * Models
             * @default []
             */
            models?: string[];
            /**
             * Region
             * @default us-east-1
             */
            region?: string;
            /**
             * Secret Access Key
             * @default
             */
            secret_access_key?: string;
            /**
             * Session Token
             * @default
             */
            session_token?: string;
            /**
             * Shared
             * @default false
             */
            shared?: boolean;
            /**
             * Token
             * @default
             */
            token?: string;
        };
        /**
         * ProviderAccountOut
         * @description Safe metadata for one provider account.
         */
        ProviderAccountOut: {
            /**
             * Account Id
             * @default
             */
            account_id: string;
            /**
             * Api Key Hint
             * @default
             */
            api_key_hint: string;
            /**
             * Auth Method
             * @default
             */
            auth_method: string;
            /**
             * Auth Type
             * @default
             */
            auth_type: string;
            /**
             * Base Url
             * @default
             */
            base_url: string;
            /** Can Manage */
            can_manage: boolean;
            /** Connected */
            connected: boolean;
            /** Id */
            id: string;
            /** Is Active */
            is_active: boolean;
            /** Label */
            label: string;
            /**
             * Models
             * @default []
             */
            models: string[];
            /**
             * Provider
             * @enum {string}
             */
            provider: "openrouter" | "chatgpt" | "amazon-bedrock" | "openai-compatible" | "claude-agent";
            /**
             * Region
             * @default
             */
            region: string;
            /**
             * Scope
             * @enum {string}
             */
            scope: "personal" | "organization";
        };
        /**
         * ProviderConfigIn
         * @description Org-wide helper-model defaults; agent defaults live in AgentConfig.
         */
        ProviderConfigIn: {
            /**
             * Small Effort
             * @default
             */
            small_effort?: string;
            /**
             * Small Model
             * @default
             */
            small_model?: string;
            /** Speech Model */
            speech_model?: string | null;
            /** Voice Cleanup Model */
            voice_cleanup_model?: string | null;
        };
        /**
         * ProviderConfigOut
         * @description Saved org-wide helper-model defaults.
         */
        ProviderConfigOut: {
            /**
             * Small Effort
             * @default
             */
            small_effort: string;
            /**
             * Small Model
             * @default
             */
            small_model: string;
            /**
             * Speech Model
             * @default
             */
            speech_model: string;
            /**
             * Voice Cleanup Model
             * @default
             */
            voice_cleanup_model: string;
        };
        /**
         * ProviderSelectionIn
         * @description Explicit active-account choice, including an empty selection.
         */
        ProviderSelectionIn: {
            /** Account Id */
            account_id: string | null;
        };
        /**
         * PublicKeyOut
         * @description SSH public key for a credential.
         */
        PublicKeyOut: {
            /** Public Key */
            public_key: string;
        };
        /**
         * PushCapabilitiesOut
         * @description The push proxy this server uses and the key it signs with (null: off).
         */
        PushCapabilitiesOut: {
            /** Proxy Url */
            proxy_url: string | null;
            /** Server Key */
            server_key: string | null;
        };
        /**
         * RecentModelOut
         * @description One recently used composer model with its effort and agent selection.
         */
        RecentModelOut: {
            /**
             * Effort
             * @default
             */
            effort: string;
            /**
             * Harness Id
             * @default native
             * @enum {string}
             */
            harness_id: "native" | "claude" | "codex";
            /**
             * Last Used At
             * Format: date-time
             */
            last_used_at: string;
            /**
             * Mode
             * @default build
             * @enum {string}
             */
            mode: "build" | "plan";
            /** Model */
            model: string;
        };
        /**
         * RecentModelSaveIn
         * @description Record one model usage (called on successful send).
         */
        RecentModelSaveIn: {
            /**
             * Effort
             * @default
             */
            effort?: string;
            /**
             * Harness Id
             * @default native
             * @enum {string}
             */
            harness_id?: "native" | "claude" | "codex";
            /**
             * Mode
             * @default build
             * @enum {string}
             */
            mode?: "build" | "plan";
            /** Model */
            model: string;
        };
        /**
         * RefreshIn
         * @description Request schema for token refresh.
         */
        RefreshIn: {
            /** Refresh Token */
            refresh_token: string;
        };
        /**
         * RegistryImportIn
         * @description The registry entry to fill the plugin editor with.
         */
        RegistryImportIn: {
            /** Name */
            name: string;
            /**
             * Version
             * @default latest
             */
            version?: string;
        };
        /**
         * RegistryImportOut
         * @description Editor values from a registry entry; nothing is saved yet.
         *
         *     ``mcp_config`` is an ``mcpServers`` JSON (secrets the user must give are
         *     ``${NAME}``, other values ``{{setting.KEY}}`` of ``settings``); ``auth`` says whether the remote signs in with OAuth and
         *     ``oauth_service_id`` names a matching MCP OAuth service, if one exists.
         */
        RegistryImportOut: {
            /**
             * Auth
             * @default none
             * @enum {string}
             */
            auth: "none" | "oauth";
            /** Description */
            description: string;
            /** Icon */
            icon: string | null;
            /** Icon Url */
            icon_url: string | null;
            /** Mcp Config */
            mcp_config: {
                [key: string]: components["schemas"]["JsonValue"];
            };
            /** Name */
            name: string;
            /** Oauth Service Id */
            oauth_service_id: string | null;
            /** Registry Name */
            registry_name: string;
            /** Registry Version */
            registry_version: string;
            /**
             * Repository Url
             * @default
             */
            repository_url: string;
            /**
             * Settings
             * @default []
             */
            settings: components["schemas"]["PluginSettingOut"][];
            /**
             * Website Url
             * @default
             */
            website_url: string;
        };
        /**
         * RegistryServerOut
         * @description An MCP Registry search result (third-party metadata, not reviewed).
         *
         *     ``integration_id`` names the catalog integration of the same entry.
         */
        RegistryServerOut: {
            /** Description */
            description: string;
            /** Integration Id */
            integration_id: string | null;
            /** Name */
            name: string;
            /**
             * Remote
             * @default false
             */
            remote: boolean;
            /**
             * Repository Url
             * @default
             */
            repository_url: string;
            /** Title */
            title: string;
            /** Version */
            version: string;
            /**
             * Website Url
             * @default
             */
            website_url: string;
        };
        /**
         * RunnerActivityOut
         * @description One user-visible workflow, with execution children grouped beneath it.
         */
        RunnerActivityOut: {
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Diagnostic */
            diagnostic: string;
            /** Id */
            id: string;
            /**
             * Kind
             * @enum {string}
             */
            kind: "operation" | "capture" | "recreate" | "deletion";
            /** Operation Ids */
            operation_ids: string[];
            /** Outcome */
            outcome: string;
            /**
             * State
             * @enum {string}
             */
            state: "attention" | "active" | "history";
            /** Summary */
            summary: string;
            /** Target Name */
            target_name: string;
            /** Title */
            title: string;
        };
        /**
         * RunnerBuildLogOut
         * @description The build log of an image definition on one runner.
         */
        RunnerBuildLogOut: {
            /** Build Log */
            build_log: string;
        };
        /**
         * RunnerCreateIn
         * @description Request schema for registering a new runner.
         */
        RunnerCreateIn: {
            /**
             * Instance
             * @default false
             */
            instance?: boolean;
            /**
             * Name
             * @default
             */
            name?: string;
        };
        /**
         * RunnerCreateOut
         * @description Response schema for runner creation — includes the plaintext API token.
         */
        RunnerCreateOut: {
            /** Api Token */
            api_token: string;
            /** Control Plane Version */
            control_plane_version: string;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Name */
            name: string;
        };
        /**
         * RunnerOut
         * @description Response schema for a runner.
         */
        RunnerOut: {
            /** Connected At */
            connected_at: string | null;
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Disconnected At */
            disconnected_at: string | null;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Name */
            name: string;
            /** Organization Id */
            organization_id: string | null;
            /** Qemu Default Disk Size Gb */
            qemu_default_disk_size_gb: number;
            /** Qemu Default Memory Mb */
            qemu_default_memory_mb: number;
            /** Qemu Default Vcpus */
            qemu_default_vcpus: number;
            /** Qemu Max Active Disk Size Gb */
            qemu_max_active_disk_size_gb: number | null;
            /** Qemu Max Active Memory Mb */
            qemu_max_active_memory_mb: number | null;
            /** Qemu Max Active Vcpus */
            qemu_max_active_vcpus: number | null;
            /** Qemu Max Disk Size Gb */
            qemu_max_disk_size_gb: number;
            /** Qemu Max Memory Mb */
            qemu_max_memory_mb: number;
            /** Qemu Max Vcpus */
            qemu_max_vcpus: number;
            /** Qemu Min Disk Size Gb */
            qemu_min_disk_size_gb: number;
            /** Qemu Min Memory Mb */
            qemu_min_memory_mb: number;
            /** Qemu Min Vcpus */
            qemu_min_vcpus: number;
            status: components["schemas"]["RunnerStatus"];
            update: components["schemas"]["RunnerSelfUpdateOut"] | null;
            /**
             * Updated At
             * Format: date-time
             */
            updated_at: string;
            /** Version */
            version: string | null;
        };
        /**
         * RunnerSelfUpdateOut
         * @description The update of a runner to the version of this backend.
         */
        RunnerSelfUpdateOut: {
            /** Auto Update */
            auto_update: boolean;
            /** Available */
            available: string | null;
            /** Can Update */
            can_update: boolean;
            /** Reason */
            reason: string | null;
            /**
             * State
             * @enum {string}
             */
            state: "" | "waiting" | "preparing" | "switching" | "done" | "failed";
            /** Target */
            target: string | null;
            /** Too Old */
            too_old: boolean;
        };
        /**
         * RunnerStatus
         * @description Connection status of a runner.
         * @enum {string}
         */
        RunnerStatus: "online" | "offline";
        /**
         * RunnerStorageOut
         * @description A runner's storage graph: runtimes, image generations and freshness.
         */
        RunnerStorageOut: {
            /**
             * Activities
             * @default []
             */
            activities: components["schemas"]["RunnerActivityOut"][];
            /** Capture Requests */
            capture_requests: components["schemas"]["StorageCaptureRequestOut"][];
            /** Generations */
            generations: components["schemas"]["StorageGenerationOut"][];
            /** Latest Complete */
            latest_complete: boolean;
            /** Latest Snapshot Id */
            latest_snapshot_id: number | null;
            /** Operations */
            operations: components["schemas"]["StorageOperationOut"][];
            /** Runner Id */
            runner_id: string;
            /** Runner Online */
            runner_online: boolean;
            /** Runtimes */
            runtimes: components["schemas"]["StorageRuntimeOut"][];
        };
        /**
         * RunnerSystemMetricsOut
         * @description Response schema for a runner system metrics snapshot.
         */
        RunnerSystemMetricsOut: {
            /** Cpu Usage Percent */
            cpu_usage_percent: number;
            /** Disk Total Bytes */
            disk_total_bytes: number;
            /** Disk Used Bytes */
            disk_used_bytes: number;
            /** Ram Total Bytes */
            ram_total_bytes: number;
            /** Ram Used Bytes */
            ram_used_bytes: number;
            /**
             * Runner Id
             * Format: uuid
             */
            runner_id: string;
            /**
             * Timestamp
             * Format: date-time
             */
            timestamp: string;
            /** Vm Metrics */
            vm_metrics: {
                [key: string]: components["schemas"]["VmMetricsOut"];
            } | null;
        };
        /**
         * RunnerUpdateIn
         * @description Request schema for updating runner QEMU resource limits/defaults.
         */
        RunnerUpdateIn: {
            /** Auto Update */
            auto_update?: boolean | null;
            /** Instance */
            instance?: boolean | null;
            /** Qemu Default Disk Size Gb */
            qemu_default_disk_size_gb?: number | null;
            /** Qemu Default Memory Mb */
            qemu_default_memory_mb?: number | null;
            /** Qemu Default Vcpus */
            qemu_default_vcpus?: number | null;
            /** Qemu Max Active Disk Size Gb */
            qemu_max_active_disk_size_gb?: number | null;
            /** Qemu Max Active Memory Mb */
            qemu_max_active_memory_mb?: number | null;
            /** Qemu Max Active Vcpus */
            qemu_max_active_vcpus?: number | null;
            /** Qemu Max Disk Size Gb */
            qemu_max_disk_size_gb?: number | null;
            /** Qemu Max Memory Mb */
            qemu_max_memory_mb?: number | null;
            /** Qemu Max Vcpus */
            qemu_max_vcpus?: number | null;
            /** Qemu Min Disk Size Gb */
            qemu_min_disk_size_gb?: number | null;
            /** Qemu Min Memory Mb */
            qemu_min_memory_mb?: number | null;
            /** Qemu Min Vcpus */
            qemu_min_vcpus?: number | null;
        };
        /**
         * RuntimeArtifact
         * @description An allowlisted runner-provisioned executable, never an arbitrary URL.
         */
        RuntimeArtifact: {
            /** Id */
            id: string;
            /** Version */
            version: string;
        };
        /**
         * ScheduledTaskIn
         * @description A new scheduled task in one of the caller's workspaces.
         */
        ScheduledTaskIn: {
            /**
             * Client Message Id
             * @description The client's own id of the message, unique in the chat. A repeat with the same id gets the answer of the first request and sends nothing twice.
             */
            client_message_id?: string | null;
            /**
             * Cron Expression
             * @default
             */
            cron_expression?: string;
            /**
             * Enabled
             * @default true
             */
            enabled?: boolean;
            /**
             * Harness Id
             * @default native
             */
            harness_id?: string;
            /**
             * Local Time
             * @default 09:00
             */
            local_time?: string;
            /**
             * Mode
             * @default build
             */
            mode?: string;
            /**
             * Model
             * @default
             */
            model?: string;
            /** Name */
            name: string;
            /** Prompt */
            prompt: string;
            /**
             * Reasoning Effort
             * @default
             */
            reasoning_effort?: string;
            /**
             * Recurrence
             * @default daily
             */
            recurrence?: string;
            /** Run Date */
            run_date?: string | null;
            /**
             * Skill Ids
             * @default []
             */
            skill_ids?: string[];
            /**
             * Timezone Name
             * @default UTC
             */
            timezone_name?: string;
            /**
             * Weekdays
             * @default []
             */
            weekdays?: number[];
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /**
         * ScheduledTaskOut
         * @description A scheduled task of the signed-in user.
         */
        ScheduledTaskOut: {
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Cron Expression */
            cron_expression: string;
            /** Enabled */
            enabled: boolean;
            /**
             * Harness Id
             * @enum {string}
             */
            harness_id: "native" | "claude" | "codex";
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /**
             * Is Running
             * @default false
             */
            is_running: boolean;
            /** Local Time */
            local_time: string;
            /**
             * Mode
             * @enum {string}
             */
            mode: "build" | "plan";
            /** Model */
            model: string;
            /** Name */
            name: string;
            /**
             * Next Run At
             * Format: date-time
             */
            next_run_at: string;
            /** Prompt */
            prompt: string;
            /** Reasoning Effort */
            reasoning_effort: string;
            /**
             * Recurrence
             * @enum {string}
             */
            recurrence: "once" | "daily" | "weekly" | "cron";
            /** Run Date */
            run_date: string | null;
            /** Skill Ids */
            skill_ids: string[];
            /** Timezone Name */
            timezone_name: string;
            /**
             * Updated At
             * Format: date-time
             */
            updated_at: string;
            /** Weekdays */
            weekdays: number[];
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /**
         * ScheduledTaskPatchIn
         * @description The fields of a scheduled task to change; absent fields stay.
         */
        ScheduledTaskPatchIn: {
            /** Cron Expression */
            cron_expression?: string | null;
            /** Enabled */
            enabled?: boolean | null;
            /** Harness Id */
            harness_id?: string | null;
            /** Local Time */
            local_time?: string | null;
            /** Mode */
            mode?: string | null;
            /** Model */
            model?: string | null;
            /** Name */
            name?: string | null;
            /** Prompt */
            prompt?: string | null;
            /** Reasoning Effort */
            reasoning_effort?: string | null;
            /** Recurrence */
            recurrence?: string | null;
            /** Run Date */
            run_date?: string | null;
            /** Skill Ids */
            skill_ids?: string[] | null;
            /** Timezone Name */
            timezone_name?: string | null;
            /** Weekdays */
            weekdays?: number[] | null;
            /** Workspace Id */
            workspace_id?: string | null;
        };
        /**
         * ScheduledTaskRunOut
         * @description One run of a scheduled task, scheduled or started manually.
         */
        ScheduledTaskRunOut: {
            /**
             * Assistant Error
             * @default
             */
            assistant_error: string;
            /**
             * Assistant Finish
             * @default
             */
            assistant_finish: string;
            /**
             * Configuration Snapshot
             * @default {}
             */
            configuration_snapshot: {
                [key: string]: unknown;
            };
            /**
             * Error
             * @default
             */
            error: string;
            /** Finished At */
            finished_at: string | null;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /**
             * Reason
             * @default
             */
            reason: string;
            /**
             * Scheduled For
             * Format: date-time
             */
            scheduled_for: string;
            /** Session Id */
            session_id: string | null;
            /** Started At */
            started_at: string | null;
            /**
             * Status
             * @enum {string}
             */
            status: "claimed" | "running" | "succeeded" | "error" | "skipped" | "interrupted";
            /**
             * Trigger
             * @enum {string}
             */
            trigger: "scheduled" | "manual";
        };
        /**
         * SkillBlobIn
         * @description One skill file to store, base64 encoded (at most 8 MiB).
         */
        SkillBlobIn: {
            /** Content Base64 */
            content_base64: string;
        };
        /**
         * SkillBlobOut
         * @description A stored skill file: the hash to save it with and its size.
         */
        SkillBlobOut: {
            /** Sha256 */
            sha256: string;
            /** Size */
            size: number;
        };
        /**
         * SkillDraftOut
         * @description An imported skill to fill the plugin editor with (not saved yet).
         *
         *     Its files are stored already; save them with the plugin by hash.
         */
        SkillDraftOut: {
            /**
             * Allowed Tools
             * @default
             */
            allowed_tools: string;
            /** Body */
            body: string;
            /**
             * Compatibility
             * @default
             */
            compatibility: string;
            /** Description */
            description: string;
            /**
             * Files
             * @default []
             */
            files: components["schemas"]["PluginSkillFileOut"][];
            /**
             * License
             * @default
             */
            license: string;
            /**
             * Metadata
             * @default {}
             */
            metadata: {
                [key: string]: string;
            };
            /** Name */
            name: string;
            /**
             * Source Url
             * @default
             */
            source_url: string;
        };
        /**
         * SkillImportIn
         * @description Where to import skills from.
         *
         *     A GitHub URL (repository, folder or SKILL.md), ``owner/repo`` or
         *     ``owner/repo/skill`` (the skills.sh form).
         */
        SkillImportIn: {
            /** Source */
            source: string;
        };
        /**
         * SkillImportOut
         * @description Skills found at an import source, not reviewed by OpenCuria.
         */
        SkillImportOut: {
            /**
             * Notices
             * @default []
             */
            notices: string[];
            /** Skills */
            skills: components["schemas"]["SkillDraftOut"][];
        };
        /**
         * SkillOut
         * @description A skill the user can select for a chat or scheduled task.
         */
        SkillOut: {
            /** Description */
            description: string;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Name */
            name: string;
            /**
             * Plugin Id
             * Format: uuid
             */
            plugin_id: string;
            /** Plugin Name */
            plugin_name: string;
            /**
             * Scope
             * @enum {string}
             */
            scope: "personal" | "organization" | "builtin";
        };
        /**
         * SkillZipImportIn
         * @description A ZIP archive of skill folders, base64 encoded (at most 8 MiB).
         */
        SkillZipImportIn: {
            /** Content Base64 */
            content_base64: string;
        };
        /**
         * SsoCallbackIn
         * @description Request schema for OIDC authorization-code callback exchange.
         */
        SsoCallbackIn: {
            /** Code */
            code: string;
            /** Redirect Uri */
            redirect_uri: string;
        };
        /**
         * SsoProviderOut
         * @description Optional SSO provider settings needed by the frontend.
         */
        SsoProviderOut: {
            /** Authorization Endpoint */
            authorization_endpoint: string | null;
            /** Client Id */
            client_id: string | null;
            /** Enabled */
            enabled: boolean;
            /** Provider */
            provider: string | null;
            /** Scope */
            scope: string | null;
        };
        /**
         * StorageCaptureRequestOut
         * @description A workspace capture in progress or waiting on the runner.
         */
        StorageCaptureRequestOut: {
            /** Child Id */
            child_id: string | null;
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Diagnostic */
            diagnostic: string;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Image  Creating Task Id */
            image__creating_task_id: string | null;
            /** Image  Name */
            image__name: string;
            /**
             * Image Id
             * Format: uuid
             */
            image_id: string;
            /** Phase */
            phase: string;
            /** Prior Running */
            prior_running: boolean;
            /** Resume Suppressed */
            resume_suppressed: boolean;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /**
         * StorageDiagnosticsOut
         * @description Completeness of the latest inventory scan of one runtime.
         */
        StorageDiagnosticsOut: {
            /**
             * Collected At
             * Format: date-time
             */
            collected_at: string;
            /** Complete */
            complete: boolean;
            /** Errors */
            errors: string[];
            /** Foreign Resource Count */
            foreign_resource_count: number;
        };
        /**
         * StorageFilesystemOut
         * @description Capacity of one filesystem holding runner storage, as last scanned.
         */
        StorageFilesystemOut: {
            /** Available Bytes */
            available_bytes: number;
            /** Capacity Bytes */
            capacity_bytes: number;
            /** Filesystem Id */
            filesystem_id: string | null;
            /** Path */
            path: string;
            /** Used Bytes */
            used_bytes: number;
        };
        /**
         * StorageGenerationOut
         * @description One image generation on a runner and the workspaces depending on it.
         */
        StorageGenerationOut: {
            /** Assignment Status */
            assignment_status: string | null;
            /** Build Job  Current Generation Id */
            build_job__current_generation_id: string | null;
            /** Build Job Id */
            build_job_id: string | null;
            /** Captured Image Id */
            captured_image_id: string | null;
            /** Definition Id */
            definition_id: string | null;
            /** Definition Name */
            definition_name: string | null;
            /** Dependencies */
            dependencies: components["schemas"]["StorageWorkspaceOut"][];
            /** Generation */
            generation: number | null;
            /** Id */
            id: string;
            /** Is Current */
            is_current: boolean;
            /**
             * Is Latest
             * @default false
             */
            is_latest: boolean;
            /** Is Pending */
            is_pending: boolean;
            /** Line Name */
            line_name: string | null;
            /**
             * Message
             * @default
             */
            message: string;
            /** Name */
            name: string;
            /** Observed State */
            observed_state: string;
            /** Origin Type */
            origin_type: string;
            /** Owner Id */
            owner_id: string | null;
            /** Owner Label */
            owner_label: string;
            /** Retention */
            retention: ("latest" | "kept" | "expires_when_unused") | null;
            /** Revision Id */
            revision_id: string | null;
            /** Runner Ref */
            runner_ref: string;
            /** Size Bytes */
            size_bytes: number | null;
            /** Size Source */
            size_source: string;
            /** Status */
            status: string;
        };
        /**
         * StorageOperationOut
         * @description An unfinished lifecycle command on the runner (no command inputs).
         */
        StorageOperationOut: {
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /**
             * Deadline At
             * Format: date-time
             */
            deadline_at: string;
            /** Deliveries */
            deliveries: number;
            /** Heartbeat At */
            heartbeat_at: string | null;
            /** Phase */
            phase: string;
            /** Target */
            target: string;
            /** Task  Error */
            task__error: string;
            /** Task  Status */
            task__status: string;
            /** Task  Type */
            task__type: string;
            /** Task  Workspace  Current Task Id */
            task__workspace__current_task_id: string | null;
            /** Task  Workspace  Name */
            task__workspace__name: string | null;
            /** Task  Workspace Id */
            task__workspace_id: string | null;
            /**
             * Task Id
             * Format: uuid
             */
            task_id: string;
        };
        /**
         * StorageRefreshOut
         * @description Acknowledgement that a full inventory scan was requested.
         */
        StorageRefreshOut: {
            /** Requested */
            requested: boolean;
            /**
             * Requested At
             * Format: date-time
             */
            requested_at: string;
            /** Runner Id */
            runner_id: string;
        };
        /**
         * StorageResourceOut
         * @description One physical storage resource a runner scan observed.
         */
        StorageResourceOut: {
            /** Aliases */
            aliases: string[];
            /** Allocated Bytes */
            allocated_bytes: number | null;
            /** Dependencies */
            dependencies: string[];
            /** File Identity */
            file_identity: string | null;
            /** Filesystem Id */
            filesystem_id: string | null;
            /** Image Id */
            image_id: string | null;
            /** Kind */
            kind: string;
            /** Logical Bytes */
            logical_bytes: number | null;
            /** Managed */
            managed: boolean;
            /** Physical Id */
            physical_id: string;
            /** Provenance */
            provenance: string;
            /** Reclaimable Bytes */
            reclaimable_bytes: number | null;
            /** Shared Bytes */
            shared_bytes: number | null;
            /** State */
            state: string;
            /** Virtual Bytes */
            virtual_bytes: number | null;
            workspace: components["schemas"]["StorageWorkspaceOut"] | null;
        };
        /**
         * StorageRuntimeOut
         * @description The latest scan of one runner runtime with its resources.
         */
        StorageRuntimeOut: {
            /** Collected At */
            collected_at: string | null;
            diagnostics: components["schemas"]["StorageDiagnosticsOut"] | null;
            /** Epoch */
            epoch: string | null;
            /** Filesystems */
            filesystems: components["schemas"]["StorageFilesystemOut"][];
            /** Fresh */
            fresh: boolean;
            /** Received At */
            received_at: string | null;
            /** Resources */
            resources: components["schemas"]["StorageResourceOut"][];
            /** Sequence */
            sequence: number | null;
            /** Snapshot Id */
            snapshot_id: number | null;
        };
        /**
         * StorageWorkspaceOut
         * @description A workspace a storage resource belongs to, as its owner may see it.
         */
        StorageWorkspaceOut: {
            /** Allocated Bytes */
            allocated_bytes: number | null;
            /** Base Image Instance Id */
            base_image_instance_id: string;
            /** Id */
            id: string;
            /**
             * Last Activity At
             * Format: date-time
             */
            last_activity_at: string;
            /** Name */
            name: string;
            /** Observed State */
            observed_state: string | null;
            /** Owner Id */
            owner_id: string;
            /** Owner Label */
            owner_label: string;
            /** Pending Base Image Instance Id */
            pending_base_image_instance_id: string | null;
            /** Status */
            status: string;
        };
        /**
         * SubagentConfigIn
         * @description Request schema for org-wide subagent depth.
         */
        SubagentConfigIn: {
            /**
             * Max Depth
             * @default 2
             */
            max_depth?: number;
        };
        /**
         * SubagentConfigOut
         * @description Response schema for org-wide subagent depth.
         */
        SubagentConfigOut: {
            /**
             * Max Depth
             * @default 2
             */
            max_depth: number;
        };
        /**
         * TaskOut
         * @description Response schema for a task.
         */
        TaskOut: {
            /** Completed At */
            completed_at: string | null;
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Error */
            error: string;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /**
             * Runner Id
             * Format: uuid
             */
            runner_id: string;
            status: components["schemas"]["TaskStatus"];
            type: components["schemas"]["TaskType"];
            /** Workspace Id */
            workspace_id: string | null;
        };
        /**
         * TaskStatus
         * @description Execution status of a dispatched task.
         * @enum {string}
         */
        TaskStatus: "pending" | "in_progress" | "completed" | "failed";
        /**
         * TaskType
         * @description Types of tasks the backend can dispatch to runners.
         * @enum {string}
         */
        TaskType: "create_workspace" | "update_workspace" | "stop_workspace" | "resume_workspace" | "remove_workspace" | "start_terminal" | "start_desktop" | "stop_desktop" | "create_image_instance" | "delete_image" | "create_workspace_from_image_instance" | "build_image" | "inject_credentials";
        /**
         * TerminalStartIn
         * @description Request schema for starting an interactive terminal.
         */
        TerminalStartIn: {
            /**
             * Client Id
             * @description Socket.IO connection id of the client that receives the terminal at once. Without it every connection of the user that watches the workspace does.
             */
            client_id?: string | null;
            /**
             * Cols
             * @default 80
             */
            cols?: number;
            /**
             * Rows
             * @default 24
             */
            rows?: number;
        };
        /**
         * TerminalStartOut
         * @description Response schema after terminal start is dispatched.
         */
        TerminalStartOut: {
            /**
             * Task Id
             * Format: uuid
             */
            task_id: string;
        };
        /**
         * TestLoginFileOut
         * @description One repository's ``.opencuria/test-logins.json``.
         */
        TestLoginFileOut: {
            /** Errors */
            errors: string[];
            /** Logins */
            logins: components["schemas"]["TestLoginOut"][];
            /** Path */
            path: string;
        };
        /**
         * TestLoginOut
         * @description A test account of the user's app: test data the user sees and copies.
         */
        TestLoginOut: {
            /** Name */
            name: string;
            /**
             * Note
             * @default
             */
            note: string;
            /** Origin */
            origin: string;
            /** Password */
            password: string;
            /** Username */
            username: string;
        };
        /**
         * TestLoginsOut
         * @description Test-login files of a workspace, or those for one local origin.
         */
        TestLoginsOut: {
            /** Files */
            files: components["schemas"]["TestLoginFileOut"][];
            /** Origin */
            origin: string | null;
        };
        /**
         * TimelineWindowIn
         * @description Optional bounds on the messages a timeline returns (message positions).
         */
        TimelineWindowIn: {
            /** Before */
            before?: number | null;
            /** Limit */
            limit?: number | null;
            /** Since */
            since?: number | null;
        };
        /**
         * TodoStatus
         * @description Lifecycle states of a session todo.
         * @enum {string}
         */
        TodoStatus: "pending" | "in_progress" | "completed" | "cancelled";
        /**
         * TokenOut
         * @description Response schema for JWT token pair.
         */
        TokenOut: {
            /** Access Token */
            access_token: string;
            /** Refresh Token */
            refresh_token: string;
        };
        /**
         * UserOrgOut
         * @description Organization info within a user response.
         */
        UserOrgOut: {
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Name */
            name: string;
            /** Role */
            role: string;
            /** Slug */
            slug: string;
        };
        /**
         * UserWithOrgsOut
         * @description Response schema for the current user with their organizations.
         */
        UserWithOrgsOut: {
            /** Email */
            email: string;
            /** First Name */
            first_name: string;
            /**
             * Has Password
             * @default true
             */
            has_password: boolean;
            /** Id */
            id: number;
            /**
             * Is Instance Admin
             * @default false
             */
            is_instance_admin: boolean;
            /** Last Name */
            last_name: string;
            /**
             * Organizations
             * @default []
             */
            organizations: components["schemas"]["UserOrgOut"][];
        };
        /**
         * VersionOut
         * @description The version of the backend, for open tabs, apps and installers.
         */
        VersionOut: {
            /** Major */
            major: number;
            /** Version */
            version: string;
        };
        /**
         * VmMetricsOut
         * @description Host-observed counters of one workspace VM; each counter may be missing.
         */
        VmMetricsOut: {
            /** Cpu Usage Percent */
            cpu_usage_percent?: number;
            /** Disk Total Bytes */
            disk_total_bytes?: number;
            /** Disk Used Bytes */
            disk_used_bytes?: number;
            /** Guest Disk Free Bytes */
            guest_disk_free_bytes?: number;
            /** Guest Disk Total Bytes */
            guest_disk_total_bytes?: number;
            /** Guest Disk Used Bytes */
            guest_disk_used_bytes?: number;
            /** Ram Total Bytes */
            ram_total_bytes?: number;
            /** Ram Used Bytes */
            ram_used_bytes?: number;
        };
        /**
         * VoiceAppContext
         * @description The app an app recording shows.
         */
        VoiceAppContext: {
            /** App Id */
            app_id: string;
            /** Name */
            name: string;
            /**
             * Platform
             * @enum {string}
             */
            platform: "android" | "ios";
            /**
             * Version
             * @default
             */
            version?: string;
        };
        /**
         * VoiceAppEvent
         * @description A log line, error, backend request or (web preview) page an app reported.
         *
         *     A page event names the page's ``url`` path, its title as ``message`` and
         *     the texts it shows.
         */
        VoiceAppEvent: {
            /** Duration Ms */
            duration_ms?: number | null;
            /**
             * Kind
             * @enum {string}
             */
            kind: "log" | "error" | "network" | "page";
            /** Level */
            level?: ("debug" | "info" | "warn" | "error") | null;
            /**
             * Message
             * @default
             */
            message?: string;
            /**
             * Method
             * @default
             */
            method?: string;
            /** Status */
            status?: number | null;
            /** T Ms */
            t_ms: number;
            /** Texts */
            texts?: string[];
            /**
             * Url
             * @default
             */
            url?: string;
        };
        /**
         * VoiceConfig
         * @description Secret-free capabilities and resource limits for the composer.
         */
        VoiceConfig: {
            /** Available */
            available: boolean;
            /**
             * Cleanup Model
             * @default
             */
            cleanup_model: string;
            /**
             * Default Model
             * @default
             */
            default_model: string;
            /**
             * Max Audio Bytes
             * @default 8388608
             */
            max_audio_bytes: number;
            /**
             * Max Duration Ms
             * @default 600000
             */
            max_duration_ms: number;
            /** Models */
            models: components["schemas"]["VoiceModel"][];
            /**
             * Reason
             * @default
             */
            reason: string;
        };
        /**
         * VoiceElement
         * @description The control under a finger or pointer, or a file's line (role ``line``).
         */
        VoiceElement: {
            /** Bounds */
            bounds?: [
                number,
                number,
                number,
                number
            ] | null;
            /** Interactive */
            interactive?: boolean | null;
            /**
             * Label
             * @default
             */
            label?: string;
            /**
             * Role
             * @default
             */
            role?: string;
            /**
             * Selector
             * @default
             */
            selector?: string;
            /**
             * Test Id
             * @default
             */
            test_id?: string;
            /**
             * Text
             * @default
             */
            text?: string;
            /**
             * Type
             * @default
             */
            type?: string;
        };
        /**
         * VoiceFrame
         * @description A desktop or app frame captured at the given recording-relative time.
         */
        VoiceFrame: {
            /** Covered By */
            covered_by?: string[];
            /** Path */
            path: string;
            /** T Ms */
            t_ms: number;
            /** Texts */
            texts?: string[];
        };
        /**
         * VoiceModel
         * @description A transcription model, independent of the agent's chat model.
         */
        VoiceModel: {
            /** Id */
            id: string;
            /** Name */
            name: string;
        };
        /**
         * VoicePointer
         * @description One sampled position or discrete pointer event.
         */
        VoicePointer: {
            element?: components["schemas"]["VoiceElement"] | null;
            /**
             * Event
             * @enum {string}
             */
            event: "move" | "down" | "up" | "leave";
            /** Mode */
            mode?: ("use" | "point") | null;
            /** T Ms */
            t_ms: number;
            target?: components["schemas"]["VoiceTarget"] | null;
            /** X */
            x?: number | null;
            /** Y */
            y?: number | null;
        };
        /**
         * VoicePreviewContext
         * @description The web preview a preview recording shows.
         */
        VoicePreviewContext: {
            /** Name */
            name: string;
            /** Url */
            url: string;
        };
        /**
         * VoiceRecordingIn
         * @description Manifest for opt-in pointing; screenshots arrive through file upload.
         */
        VoiceRecordingIn: {
            app?: components["schemas"]["VoiceAppContext"] | null;
            /**
             * Cleanup Model
             * @default
             */
            cleanup_model?: string;
            /**
             * Cleanup Warning
             * @default
             */
            cleanup_warning?: string;
            /** Duration Ms */
            duration_ms: number;
            /** Events */
            events?: components["schemas"]["VoiceAppEvent"][];
            /** Frames */
            frames: components["schemas"]["VoiceFrame"][];
            /** Pointers */
            pointers: components["schemas"]["VoicePointer"][];
            preview?: components["schemas"]["VoicePreviewContext"] | null;
            /**
             * Raw Text
             * @default
             */
            raw_text?: string;
            /**
             * Recording Id
             * Format: uuid
             */
            recording_id: string;
            /** Segments */
            segments: components["schemas"]["VoiceSegment"][];
            /**
             * Speech Model
             * @default
             */
            speech_model?: string;
            /** Text */
            text: string;
            /**
             * Timing
             * @enum {string}
             */
            timing: "provider" | "approximate";
            /** Views */
            views?: components["schemas"]["VoiceView"][];
        };
        /**
         * VoiceRecordingOut
         * @description Entry point the user can include in their agent prompt.
         */
        VoiceRecordingOut: {
            /** Path */
            path: string;
        };
        /**
         * VoiceSegment
         * @description A phrase and its interval relative to microphone recording start.
         */
        VoiceSegment: {
            /** End Ms */
            end_ms: number;
            /**
             * Raw Text
             * @default
             */
            raw_text?: string;
            /** Start Ms */
            start_ms: number;
            /** Text */
            text: string;
        };
        /**
         * VoiceSegmentOut
         * @description A transcript phrase as returned: every field present.
         */
        VoiceSegmentOut: {
            /** End Ms */
            end_ms: number;
            /**
             * Raw Text
             * @default
             */
            raw_text: string;
            /** Start Ms */
            start_ms: number;
            /** Text */
            text: string;
        };
        /**
         * VoiceTarget
         * @description Original image pixels, a recorded frame, a text file or a web page.
         *
         *     A file is a grid of characters: ``width`` is its longest line's length,
         *     ``height`` its number of lines; pointer ``x``/``y`` are a zero-based column
         *     and line. A page of a web preview is its visible area in CSS pixels;
         *     ``path`` is the page's path on the preview.
         */
        VoiceTarget: {
            /** Height */
            height: number;
            /**
             * Kind
             * @enum {string}
             */
            kind: "image" | "desktop" | "app" | "file" | "page";
            /** Path */
            path: string;
            /** Width */
            width: number;
        };
        /**
         * VoiceTranscribeIn
         * @description One complete, independently decodable browser recording.
         */
        VoiceTranscribeIn: {
            /** Audio Base64 */
            audio_base64: string;
            /** Duration Ms */
            duration_ms: number;
            /** Mime Type */
            mime_type: string;
        };
        /**
         * VoiceTranscript
         * @description Global edited text with independently timed ASR source phrases.
         */
        VoiceTranscript: {
            /**
             * Cleanup Model
             * @default
             */
            cleanup_model: string;
            /**
             * Cleanup Warning
             * @default
             */
            cleanup_warning: string;
            /**
             * Raw Text
             * @default
             */
            raw_text: string;
            /** Segments */
            segments: components["schemas"]["VoiceSegmentOut"][];
            /**
             * Segments Kind
             * @default source
             * @constant
             */
            segments_kind: "source";
            /**
             * Speech Model
             * @default
             */
            speech_model: string;
            /** Text */
            text: string;
            /**
             * Timing
             * @enum {string}
             */
            timing: "provider" | "approximate";
        };
        /**
         * VoiceView
         * @description What part of an image or file was on screen from ``t_ms`` on.
         */
        VoiceView: {
            /**
             * Approximate
             * @default false
             */
            approximate?: boolean;
            /** Region */
            region?: [
                number,
                number,
                number,
                number
            ] | null;
            /** T Ms */
            t_ms: number;
            target?: components["schemas"]["VoiceTarget"] | null;
        };
        /**
         * WebsiteLoginIn
         * @description User name, secrets and origins of a website login.
         *
         *     On update, null keeps a field and an empty ``totp_seed`` removes it.
         *     Password and TOTP seed are write-only.
         */
        WebsiteLoginIn: {
            /** Allowed Origins */
            allowed_origins?: string[] | null;
            /** Password */
            password?: string | null;
            /** Totp Seed */
            totp_seed?: string | null;
            /** Username */
            username?: string | null;
        };
        /**
         * WindowsActivationStatus
         * @description Last activation result reported by the runner.
         * @enum {string}
         */
        WindowsActivationStatus: "pending" | "activated" | "failed" | "not_activated";
        /**
         * WindowsKeyAssignmentOut
         * @description One workspace seat of a key, shown by owner label only.
         */
        WindowsKeyAssignmentOut: {
            activation_status: components["schemas"]["WindowsActivationStatus"];
            /** Owner Label */
            owner_label: string;
        };
        /**
         * WindowsLicenseKind
         * @description What a Windows workspace is licensed by.
         * @enum {string}
         */
        WindowsLicenseKind: "device_key" | "user" | "unlicensed";
        /**
         * WindowsLicenseMemberOut
         * @description An organization member and whether they hold a Windows user license.
         *
         *     ``user_id`` is the user's primary key as a string (clients treat it as an
         *     opaque identifier for the ``users/{user_id}/`` endpoints).
         */
        WindowsLicenseMemberOut: {
            /** Label */
            label: string;
            /** Licensed */
            licensed: boolean;
            /** User Id */
            user_id: string;
        };
        /**
         * WindowsLicenseUsageOut
         * @description Live Windows workspaces of the organization by license kind.
         */
        WindowsLicenseUsageOut: {
            /** Device Key */
            device_key: number;
            /** Running */
            running: number;
            /** Unlicensed */
            unlicensed: number;
            /** User */
            user: number;
            /** Windows Workspaces */
            windows_workspaces: number;
        };
        /**
         * WindowsLicensingOut
         * @description The organization's Windows license settings and usage (admins only).
         */
        WindowsLicensingOut: {
            /** Kms Host */
            kms_host: string;
            /** Max Running */
            max_running: number | null;
            /** Members */
            members: components["schemas"]["WindowsLicenseMemberOut"][];
            /**
             * Mode
             * @enum {string}
             */
            mode: "per_device" | "per_user" | "unlicensed";
            /** Product Keys */
            product_keys: components["schemas"]["WindowsProductKeyOut"][];
            usage: components["schemas"]["WindowsLicenseUsageOut"];
            /** User License Seats */
            user_license_seats: number;
        };
        /**
         * WindowsLicensingUpdateIn
         * @description Partial policy update; an explicit ``max_running: null`` clears the cap.
         */
        WindowsLicensingUpdateIn: {
            /** Kms Host */
            kms_host?: string | null;
            /** Max Running */
            max_running?: number | null;
            /** Mode */
            mode?: string | null;
            /** User License Seats */
            user_license_seats?: number | null;
        };
        /**
         * WindowsProductKeyCreateIn
         * @description Add a Retail or MAK product key with a number of device seats.
         */
        WindowsProductKeyCreateIn: {
            /**
             * Label
             * @default
             */
            label?: string;
            /**
             * Product Key
             * Format: password
             */
            product_key: string;
            /**
             * Seats
             * @default 1
             */
            seats?: number;
        };
        /**
         * WindowsProductKeyOut
         * @description A product key of the pool (write-only key, display suffix only).
         */
        WindowsProductKeyOut: {
            /** Assignments */
            assignments: components["schemas"]["WindowsKeyAssignmentOut"][];
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Key Suffix */
            key_suffix: string;
            /** Label */
            label: string;
            /** Seats */
            seats: number;
            /** Used Seats */
            used_seats: number;
        };
        /**
         * WindowsProductKeyUpdateIn
         * @description Change a key's label or seats; the key itself cannot be changed.
         */
        WindowsProductKeyUpdateIn: {
            /** Label */
            label?: string | null;
            /** Seats */
            seats?: number | null;
        };
        /**
         * WorkspaceAccess
         * @description What one user may do in a workspace; each level includes the ones before.
         *
         *     The owner alone shares the workspace, chooses its credentials and plugins
         *     (their own secrets) and captures images from it (images they own).
         * @enum {string}
         */
        WorkspaceAccess: "previews" | "use" | "manage" | "owner";
        /**
         * WorkspaceCreateIn
         * @description Request schema for creating a workspace.
         */
        WorkspaceCreateIn: {
            /**
             * Credential Ids
             * @default []
             */
            credential_ids?: string[];
            /**
             * Desktop Height
             * @default 1080
             */
            desktop_height?: number;
            /**
             * Desktop Width
             * @default 1920
             */
            desktop_width?: number;
            /**
             * Image Instance Id
             * Format: uuid
             */
            image_instance_id: string;
            /** Name */
            name: string;
            /**
             * Plugin Ids
             * @default []
             */
            plugin_ids?: string[];
            /** Qemu Disk Size Gb */
            qemu_disk_size_gb?: number | null;
            /** Qemu Memory Mb */
            qemu_memory_mb?: number | null;
            /** Qemu Vcpus */
            qemu_vcpus?: number | null;
            /** Runner Id */
            runner_id?: string | null;
        };
        /**
         * WorkspaceCreateOut
         * @description Response schema after workspace creation is dispatched.
         */
        WorkspaceCreateOut: {
            /**
             * Plugin Ids
             * @default []
             */
            plugin_ids: string[];
            /** Status */
            status: string;
            /**
             * Task Id
             * Format: uuid
             */
            task_id: string;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /**
         * WorkspaceDiskUsageOut
         * @description Last observed filesystem usage inside a workspace.
         */
        WorkspaceDiskUsageOut: {
            /** Free Bytes */
            free_bytes: number;
            /**
             * Observed At
             * Format: date-time
             */
            observed_at: string;
            /** Total Bytes */
            total_bytes: number;
            /** Used Bytes */
            used_bytes: number;
        };
        /**
         * WorkspaceFromImageInstanceIn
         * @description Request schema for creating a workspace from an image instance.
         */
        WorkspaceFromImageInstanceIn: {
            /**
             * Credential Ids
             * @default []
             */
            credential_ids?: string[];
            /**
             * Name
             * @default
             */
            name?: string;
            /**
             * Plugin Ids
             * @default []
             */
            plugin_ids?: string[];
        };
        /**
         * WorkspaceFromImageInstanceOut
         * @description Response schema after workspace creation from an image is dispatched.
         */
        WorkspaceFromImageInstanceOut: {
            /**
             * Plugin Ids
             * @default []
             */
            plugin_ids: string[];
            /** Status */
            status: string;
            /**
             * Task Id
             * Format: uuid
             */
            task_id: string;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /**
         * WorkspaceOperation
         * @description Current blocking lifecycle operation running against a workspace.
         * @enum {string}
         */
        WorkspaceOperation: "creating" | "starting" | "stopping" | "restarting" | "removing" | "capturing_image" | "resetting" | "updating" | "synchronizing_credentials";
        /**
         * WorkspaceOut
         * @description Response schema for a workspace.
         */
        WorkspaceOut: {
            /** @default owner */
            access: components["schemas"]["WorkspaceAccess"];
            active_operation: components["schemas"]["WorkspaceOperation"] | null;
            /** Auto Stop At */
            auto_stop_at: string | null;
            /** Auto Stop Timeout Minutes */
            auto_stop_timeout_minutes: number | null;
            base_image: components["schemas"]["ImageVersionRefOut"] | null;
            /** Base Image Name */
            base_image_name: string | null;
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Created By Id */
            created_by_id: number;
            /**
             * Credential Ids
             * @default []
             */
            credential_ids: string[];
            /**
             * Credentials Present
             * @default false
             */
            credentials_present: boolean;
            /**
             * Delete Attempt Count
             * @default 0
             */
            delete_attempt_count: number;
            /** Delete Confirmed At */
            delete_confirmed_at: string | null;
            /**
             * Delete Last Error
             * @default
             */
            delete_last_error: string;
            /** Delete Requested At */
            delete_requested_at: string | null;
            /** Delete Started At */
            delete_started_at: string | null;
            /**
             * Desktop Height
             * @default 1080
             */
            desktop_height: number;
            /**
             * Desktop Width
             * @default 1920
             */
            desktop_width: number;
            disk_usage: components["schemas"]["WorkspaceDiskUsageOut"] | null;
            /**
             * Guest Os
             * @default linux
             * @enum {string}
             */
            guest_os: "linux" | "windows";
            /**
             * Has Active Session
             * @default false
             */
            has_active_session: boolean;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /**
             * Intervention Required
             * @default false
             */
            intervention_required: boolean;
            /**
             * Last Activity At
             * Format: date-time
             */
            last_activity_at: string;
            /**
             * Lifecycle Diagnostic
             * @default
             */
            lifecycle_diagnostic: string;
            /** Name */
            name: string;
            /**
             * Owner Label
             * @default
             */
            owner_label: string;
            pending_base_image: components["schemas"]["ImageVersionRefOut"] | null;
            /**
             * Plugin Ids
             * @default []
             */
            plugin_ids: string[];
            /** Qemu Disk Size Gb */
            qemu_disk_size_gb: number;
            /** Qemu Memory Mb */
            qemu_memory_mb: number;
            /** Qemu Vcpus */
            qemu_vcpus: number;
            /**
             * Runner Id
             * Format: uuid
             */
            runner_id: string;
            /**
             * Runner Online
             * @default false
             */
            runner_online: boolean;
            /** @default private */
            sharing: components["schemas"]["WorkspaceSharing"];
            status: components["schemas"]["WorkspaceStatus"];
            /**
             * Updated At
             * Format: date-time
             */
            updated_at: string;
            windows_license: components["schemas"]["WorkspaceWindowsLicenseOut"] | null;
        };
        /**
         * WorkspacePluginSettingsIn
         * @description The values of an enabled plugin's settings, by key (never secrets).
         */
        WorkspacePluginSettingsIn: {
            /** Values */
            values: {
                [key: string]: string;
            };
        };
        /**
         * WorkspacePluginSettingsOut
         * @description An enabled plugin's settings and their values in a workspace.
         *
         *     ``values`` holds every setting (defaults where none was given);
         *     ``missing`` names required settings without a value -- the plugin
         *     waits for them.
         */
        WorkspacePluginSettingsOut: {
            /**
             * Missing
             * @default []
             */
            missing: string[];
            /**
             * Plugin Id
             * Format: uuid
             */
            plugin_id: string;
            /** Plugin Name */
            plugin_name: string;
            /** Settings */
            settings: components["schemas"]["PluginSettingOut"][];
            /** Values */
            values: {
                [key: string]: string;
            };
        };
        /**
         * WorkspacePluginSetupOut
         * @description A plugin's setup in a workspace.
         *
         *     ``current``: the state belongs to the plugin's current script, settings
         *     and image (otherwise it runs again). ``log`` is the tail of the output.
         */
        WorkspacePluginSetupOut: {
            /**
             * Current
             * @default true
             */
            current: boolean;
            /** Exit Code */
            exit_code: number | null;
            /** Finished At */
            finished_at: string | null;
            /** Icon Url */
            icon_url: string | null;
            /**
             * Log
             * @default
             */
            log: string;
            /**
             * Plugin Id
             * Format: uuid
             */
            plugin_id: string;
            /** Plugin Name */
            plugin_name: string;
            /** Started At */
            started_at: string | null;
            /**
             * Status
             * @enum {string}
             */
            status: "pending" | "running" | "ready" | "failed";
        };
        /**
         * WorkspaceRecreateIn
         * @description Recreate a workspace on its own version (reset) or the latest (update).
         */
        WorkspaceRecreateIn: {
            /**
             * Image Id
             * Format: uuid
             */
            image_id: string;
        };
        /**
         * WorkspaceRecreateOut
         * @description Response after a recreate was accepted.
         */
        WorkspaceRecreateOut: {
            active_operation: components["schemas"]["WorkspaceOperation"] | null;
            /**
             * Task Id
             * Format: uuid
             */
            task_id: string;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /**
         * WorkspaceSharing
         * @description How far the owner shares a workspace with its organization's members.
         * @enum {string}
         */
        WorkspaceSharing: "private" | "previews" | "use" | "manage";
        /**
         * WorkspaceStatus
         * @description Control-plane workspace state; separate from observed guest power state.
         * @enum {string}
         */
        WorkspaceStatus: "creating" | "running" | "stopped" | "failed" | "pending_deletion" | "deleting" | "deleted" | "delete_failed";
        /**
         * WorkspaceUpdateIn
         * @description Request schema for updating workspace metadata.
         */
        WorkspaceUpdateIn: {
            /** Credential Ids */
            credential_ids?: string[] | null;
            /** Desktop Height */
            desktop_height?: number | null;
            /** Desktop Width */
            desktop_width?: number | null;
            /** Name */
            name?: string | null;
            /** Plugin Ids */
            plugin_ids?: string[] | null;
            /** Qemu Disk Size Gb */
            qemu_disk_size_gb?: number | null;
            /** Qemu Memory Mb */
            qemu_memory_mb?: number | null;
            /** Qemu Vcpus */
            qemu_vcpus?: number | null;
            sharing?: components["schemas"]["WorkspaceSharing"] | null;
        };
        /**
         * WorkspaceUpdateOut
         * @description Response schema for workspace metadata updates.
         */
        WorkspaceUpdateOut: {
            active_operation: components["schemas"]["WorkspaceOperation"] | null;
            /**
             * Credential Ids
             * @default []
             */
            credential_ids: string[];
            /** Credential Sync Detail */
            credential_sync_detail: string | null;
            /**
             * Credential Sync Status
             * @default not_required
             * @enum {string}
             */
            credential_sync_status: "synced" | "pending" | "failed" | "not_required";
            /**
             * Credentials Present
             * @default false
             */
            credentials_present: boolean;
            /**
             * Desktop Height
             * @default 1080
             */
            desktop_height: number;
            /**
             * Desktop Width
             * @default 1920
             */
            desktop_width: number;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /**
             * Intervention Required
             * @default false
             */
            intervention_required: boolean;
            /**
             * Lifecycle Diagnostic
             * @default
             */
            lifecycle_diagnostic: string;
            /** Name */
            name: string;
            /**
             * Plugin Ids
             * @default []
             */
            plugin_ids: string[];
            /** Qemu Disk Size Gb */
            qemu_disk_size_gb: number;
            /** Qemu Memory Mb */
            qemu_memory_mb: number;
            /** Qemu Vcpus */
            qemu_vcpus: number;
            /** @default private */
            sharing: components["schemas"]["WorkspaceSharing"];
            /**
             * Updated At
             * Format: date-time
             */
            updated_at: string;
        };
        /**
         * WorkspaceWindowsLicenseOut
         * @description License state of a Windows workspace, shown to its owner.
         */
        WorkspaceWindowsLicenseOut: {
            /**
             * Activation Code
             * @default
             */
            activation_code: string;
            activation_status: components["schemas"]["WindowsActivationStatus"];
            kind: components["schemas"]["WindowsLicenseKind"];
        };
    };
    responses: never;
    parameters: never;
    requestBodies: never;
    headers: never;
    pathItems: never;
}
export type $defs = Record<string, never>;
export interface operations {
    apps_harness_api_settings_list_org_agent_configs: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["AgentConfigOut"][];
                };
            };
            /** @description Unauthorized */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_settings_save_org_agent_configs: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["AgentConfigSaveIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["AgentConfigOut"][];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Unauthorized */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_mobile_apps_api_list_apps: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["AppOut"][];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_mobile_apps_api_get_app: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                app_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["AppDetailOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_mobile_apps_api_delete_app: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                app_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description No Content */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_mobile_apps_api_create_gateway_session: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                app_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["AppGatewaySessionOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_mobile_apps_api_download_file: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                app_id: string;
                version_id: string;
                sha256: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_mobile_apps_api_get_manifest: {
        parameters: {
            query: {
                platform: string;
            };
            header?: never;
            path: {
                app_id: string;
                version_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["AppManifestOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_accounts_api_list_api_key_permissions: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["APIKeyPermissionOut"][];
                };
            };
        };
    };
    apps_accounts_api_list_api_keys: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["APIKeyOut"][];
                };
            };
        };
    };
    apps_accounts_api_create_api_key: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["APIKeyCreateIn"];
            };
        };
        responses: {
            /** @description Created */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["APIKeyCreatedOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_accounts_api_delete_api_key: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                key_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description No Content */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_accounts_api_update_api_key: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                key_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["APIKeyUpdateIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["APIKeyOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_oauth_server_api_list_connected_apps: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ConnectedAppsOut"];
                };
            };
        };
    };
    apps_oauth_server_api_revoke_connected_app: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                grant_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description No Content */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_accounts_api_login: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["LoginIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TokenOut"];
                };
            };
            /** @description Unauthorized */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Too Many Requests */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_accounts_api_logout: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description No Content */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
        };
    };
    apps_accounts_api_me: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["UserWithOrgsOut"];
                };
            };
        };
    };
    apps_organizations_api_member_profile_update_me: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ProfileUpdateIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["UserWithOrgsOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_accounts_api_change_password: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["PasswordChangeIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TokenOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Too Many Requests */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_accounts_api_forgot_password: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["PasswordForgotIn"];
            };
        };
        responses: {
            /** @description No Content */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Too Many Requests */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_accounts_api_reset_password: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["PasswordResetIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["PasswordResetOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Too Many Requests */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_accounts_api_check_password_reset: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["PasswordResetLinkIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["PasswordResetOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Too Many Requests */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_accounts_api_providers: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["AuthProvidersOut"];
                };
            };
        };
    };
    apps_accounts_api_refresh: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["RefreshIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TokenOut"];
                };
            };
            /** @description Unauthorized */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_accounts_api_list_sessions: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LoginSessionOut"][];
                };
            };
        };
    };
    apps_accounts_api_end_all_sessions: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description No Content */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
        };
    };
    apps_accounts_api_end_session: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                session_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description No Content */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_accounts_api_sso_callback: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["SsoCallbackIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TokenOut"];
                };
            };
            /** @description Unauthorized */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_runners_api_images_list_captured_images: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["CapturedImageOut"][];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_images_rename_captured_image: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                captured_image_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["CapturedImageUpdateIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["CapturedImageOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_images_create_workspace_from_captured_image: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                captured_image_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["WorkspaceFromImageInstanceIn"];
            };
        };
        responses: {
            /** @description Accepted */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WorkspaceFromImageInstanceOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_harness_api_settings_get_org_computer_use_config: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ComputerUseConfigOut"];
                };
            };
            /** @description Unauthorized */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_settings_save_org_computer_use_config: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ComputerUseConfigIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ComputerUseConfigOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Unauthorized */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_credentials_api_credentials_list_credential_services: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["CredentialServiceWithActivationOut"][];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_credentials_api_oauth_connect: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                service_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["OAuthConnectIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["OAuthConnectOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["OAuthErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["OAuthErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["OAuthErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["OAuthErrorOut"];
                };
            };
        };
    };
    apps_credentials_api_credentials_list_credentials: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["CredentialOut"][];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_credentials_api_credentials_create_credential: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["CredentialCreateIn"];
            };
        };
        responses: {
            /** @description Created */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["CredentialOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_credentials_api_credentials_delete_credential: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                credential_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description No Content */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_credentials_api_credentials_update_credential: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                credential_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["CredentialUpdateIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["CredentialOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_credentials_api_oauth_disconnect: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                credential_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description No Content */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["OAuthErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["OAuthErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["OAuthErrorOut"];
                };
            };
        };
    };
    apps_credentials_api_oauth_reconnect: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                credential_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["OAuthConnectIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["OAuthConnectOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["OAuthErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["OAuthErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["OAuthErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["OAuthErrorOut"];
                };
            };
        };
    };
    apps_credentials_api_credentials_get_public_key: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                credential_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["PublicKeyOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_credentials_api_credentials_list_credential_usage: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                credential_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["CredentialUsageOut"][];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_harness_api_conversations_list_harness_conversations: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HarnessConversationOut"][];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_engines_list_harness_engines: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HarnessEngineOut"][];
                };
            };
            /** @description Unauthorized */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_engines_list_engine_models: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                engine_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["EngineModelOut"][];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Unauthorized */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Bad Gateway */
            502: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_sessions_delete_harness_session: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                session_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description No Content */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_sessions_patch_harness_session: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                session_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["HarnessSessionPatchIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HarnessSessionOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_sessions_abort_harness_session: {
        parameters: {
            query?: {
                client_request_id?: string | null;
            };
            header?: never;
            path: {
                session_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HarnessSessionOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_sessions_fork_harness_session: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                session_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["HarnessForkIn"];
            };
        };
        responses: {
            /** @description Created */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HarnessSessionOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_sessions_send_harness_message: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                session_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["HarnessMessageIn"];
            };
        };
        responses: {
            /** @description Accepted */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HarnessSessionOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Unauthorized */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_sessions_edit_harness_message: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                session_id: string;
                message_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["HarnessMessageEditIn"];
            };
        };
        responses: {
            /** @description Accepted */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HarnessSessionOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Unauthorized */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_conversations_dismiss_harness_notice: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                session_id: string;
                message_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description No Content */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_sessions_set_harness_session_mode: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                session_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["HarnessModeIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HarnessSessionOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_conversations_get_harness_part: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                session_id: string;
                part_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_conversations_resolve_harness_permission: {
        parameters: {
            query?: {
                client_request_id?: string | null;
            };
            header?: never;
            path: {
                session_id: string;
                request_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["HarnessPermissionResolveIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HarnessPermissionOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Unauthorized */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_conversations_resolve_harness_question: {
        parameters: {
            query?: {
                client_request_id?: string | null;
            };
            header?: never;
            path: {
                session_id: string;
                question_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["HarnessQuestionResolveIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HarnessQuestionOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Unauthorized */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_conversations_mark_harness_session_read: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                session_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description No Content */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_scheduled_messages_schedule_harness_message: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                session_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["HarnessScheduledMessageIn"];
            };
        };
        responses: {
            /** @description Created */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HarnessScheduledMessageOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_scheduled_messages_withdraw_harness_scheduled_message: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                session_id: string;
                message_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HarnessScheduledMessageOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_scheduled_messages_reschedule_harness_message: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                session_id: string;
                message_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["HarnessScheduledMessagePatchIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HarnessScheduledMessageOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_scheduled_messages_send_harness_scheduled_message: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                session_id: string;
                message_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Accepted */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HarnessSessionOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_sessions_steer_harness_session: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                session_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["HarnessSteerIn"];
            };
        };
        responses: {
            /** @description Accepted */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HarnessSteerOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_sessions_withdraw_harness_steer: {
        parameters: {
            query?: {
                client_request_id?: string | null;
            };
            header?: never;
            path: {
                session_id: string;
                steer_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HarnessSteerOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_conversations_get_harness_timeline: {
        parameters: {
            query?: {
                limit?: number | null;
                before?: number | null;
                since?: number | null;
            };
            header?: never;
            path: {
                session_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_conversations_list_harness_todos: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                session_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HarnessTodoOut"][];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_conversations_mark_harness_session_unread: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                session_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description No Content */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    config_urls_health_check: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HealthOut"];
                };
            };
        };
    };
    apps_runners_api_image_definitions_list_image_definitions: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ImageDefinitionOut"][];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_image_definitions_create_image_definition: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ImageDefinitionCreateIn"];
            };
        };
        responses: {
            /** @description Created */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ImageDefinitionOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_image_definitions_update_image_definition: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                definition_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ImageDefinitionUpdateIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ImageDefinitionOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_image_definitions_activate_image_definition: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                definition_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ImageDefinitionOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_image_definitions_duplicate_image_definition: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                definition_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ImageDefinitionDuplicateIn"];
            };
        };
        responses: {
            /** @description Created */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ImageDefinitionOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_image_definitions_list_image_definition_runner_builds: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                definition_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ImageBuildJobListOut"][];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_image_definitions_create_image_definition_runner_build: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                definition_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ImageBuildJobCreateIn"];
            };
        };
        responses: {
            /** @description Accepted */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ImageBuildJobOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_image_definitions_update_image_definition_runner_build: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                definition_id: string;
                runner_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ImageBuildJobUpdateIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ImageBuildJobOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_image_definitions_get_image_definition_runner_build_log: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                definition_id: string;
                runner_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RunnerBuildLogOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_images_list_image_deletions: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DeletionRequestOut"][];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_images_request_image_deletion: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ImageDeletionIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DeletionRequestOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_images_preview_image_deletion: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ImageDeletionIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DeletionGraphOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_images_cancel_image_deletion: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                request_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DeletionRequestOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_instance_api_get_instance_update: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["InstanceUpdateOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_instance_api_change_instance_update: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["InstanceUpdateIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["InstanceUpdateOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_organizations_api_invitations_accept_invitation: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["InvitationLinkIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["InvitationAcceptedOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Too Many Requests */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_organizations_api_invitations_preview_invitation: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["InvitationLinkIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["InvitationPreviewOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Too Many Requests */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_organizations_api_invitations_register_invitation: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["InvitationRegisterIn"];
            };
        };
        responses: {
            /** @description Created */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TokenOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Too Many Requests */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_licensing_api_get_windows_licensing: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                org_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WindowsLicensingOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_licensing_api_update_windows_licensing: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                org_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["WindowsLicensingUpdateIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WindowsLicensingOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_licensing_api_add_windows_product_key: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                org_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["WindowsProductKeyCreateIn"];
            };
        };
        responses: {
            /** @description Created */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WindowsProductKeyOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_licensing_api_delete_windows_product_key: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                org_id: string;
                key_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description No Content */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_licensing_api_update_windows_product_key: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                org_id: string;
                key_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["WindowsProductKeyUpdateIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WindowsProductKeyOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_licensing_api_grant_windows_user_license: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                org_id: string;
                user_id: number;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WindowsLicensingOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_licensing_api_revoke_windows_user_license: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                org_id: string;
                user_id: number;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WindowsLicensingOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_notifications_api_capabilities: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["PushCapabilitiesOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_notifications_api_register_device: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                device_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["DeviceRegistrationIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DeviceOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_notifications_api_unregister_device: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                device_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description No Content */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_notifications_api_activity_snapshot: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                device_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ActivitySnapshotOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_notifications_api_register_activity: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                device_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ActivityRegistrationIn"];
            };
        };
        responses: {
            /** @description No Content */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_oauth_server_api_get_consent: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                request_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ConsentOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_oauth_server_api_decide_consent: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                request_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ConsentDecisionIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ConsentDecisionOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_credentials_api_credentials_list_org_credential_services: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["CredentialServiceWithActivationOut"][];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_credentials_api_credentials_create_org_credential_service: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["CredentialServiceCreateIn"];
            };
        };
        responses: {
            /** @description Created */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["CredentialServiceWithActivationOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_credentials_api_credentials_toggle_org_credential_service_activation: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                service_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["CredentialServiceActivationToggleIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["CredentialServiceWithActivationOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_organizations_api_organizations_create_organization: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["OrganizationCreateIn"];
            };
        };
        responses: {
            /** @description Created */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["OrganizationOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_organizations_api_organizations_get_organization: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                org_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["OrganizationOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_organizations_api_members_list_invitations: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                org_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["InvitationOut"][];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_organizations_api_members_create_invitation: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                org_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["InvitationCreateIn"];
            };
        };
        responses: {
            /** @description Created */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["IssuedInvitationOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_organizations_api_members_revoke_invitation: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                org_id: string;
                invitation_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description No Content */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_organizations_api_members_resend_invitation: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                org_id: string;
                invitation_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["IssuedInvitationOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_organizations_api_members_list_members: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                org_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["MemberOut"][];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_organizations_api_members_remove_member: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                org_id: string;
                user_id: number;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description No Content */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_organizations_api_members_change_member_role: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                org_id: string;
                user_id: number;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["MemberRoleIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["MemberOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_organizations_api_members_create_password_reset_link: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                org_id: string;
                user_id: number;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["PasswordResetLinkOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_organizations_api_organizations_update_workspace_policy: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                org_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["OrganizationWorkspacePolicyUpdateIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["OrganizationOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_plugins_api_list_plugins: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["PluginOut"][];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_plugins_api_create_plugin: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["PluginCreateIn"];
            };
        };
        responses: {
            /** @description Created */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["PluginOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_plugins_api_list_core_plugins: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["CorePluginOut"][];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_plugins_api_set_core_plugin: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                plugin_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["CorePluginIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["CorePluginOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_plugins_api_plugin_icon: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                sha256: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_plugins_api_import_plugin: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["PluginImportIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["PluginImportOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_plugins_api_search_registry: {
        parameters: {
            query?: {
                search?: string;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RegistryServerOut"][];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Bad Gateway */
            502: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_plugins_api_import_registry_server: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["RegistryImportIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RegistryImportOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Bad Gateway */
            502: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_plugins_api_upload_skill_file: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["SkillBlobIn"];
            };
        };
        responses: {
            /** @description Created */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["SkillBlobOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_plugins_api_import_skills: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["SkillImportIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["SkillImportOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_plugins_api_import_skills_zip: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["SkillZipImportIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["SkillImportOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_plugins_api_delete_plugin: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                plugin_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description No Content */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_plugins_api_update_plugin: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                plugin_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["PluginUpdateIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["PluginOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_plugins_api_toggle_plugin_activation: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                plugin_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["PluginActivationIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["PluginOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_plugins_api_skill_file: {
        parameters: {
            query: {
                path: string;
            };
            header?: never;
            path: {
                plugin_id: string;
                skill_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_previews_api_open_preview: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["PreviewOpenIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["PreviewOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_previews_api_preview_certificate: {
        parameters: {
            query?: {
                domain?: string;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description No Content */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_previews_api_preview_entry: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                key: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["PreviewEntryIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["PreviewEntryOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_previews_api_preview_test_logins: {
        parameters: {
            query: {
                port: number;
            };
            header?: never;
            path: {
                key: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TestLoginsOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_harness_api_settings_get_org_provider_config: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ProviderConfigOut"];
                };
            };
            /** @description Unauthorized */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_settings_save_org_provider_config: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ProviderConfigIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ProviderConfigOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Unauthorized */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_provider_accounts_list_provider_accounts: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ProviderAccountOut"][];
                };
            };
            /** @description Unauthorized */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_provider_accounts_create_provider_account: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                provider: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ProviderAccountIn"];
            };
        };
        responses: {
            /** @description Created */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ProviderAccountOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Unauthorized */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_provider_accounts_update_provider_account: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                provider: string;
                account_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ProviderAccountIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ProviderAccountOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Unauthorized */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_provider_accounts_delete_provider_account: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                provider: string;
                account_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description No Content */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Unauthorized */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_provider_accounts_cancel_chatgpt_oauth: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ChatGPTOAuthCancelIn"];
            };
        };
        responses: {
            /** @description No Content */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Unauthorized */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_provider_accounts_start_chatgpt_oauth: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ChatGPTOAuthStartIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ChatGPTOAuthStartOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Unauthorized */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Bad Gateway */
            502: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_provider_accounts_poll_chatgpt_oauth_status: {
        parameters: {
            query: {
                flow_id: string;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ChatGPTOAuthStatusOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Unauthorized */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Gone */
            410: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Bad Gateway */
            502: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_provider_accounts_select_provider_account: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                provider: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ProviderSelectionIn"];
            };
        };
        responses: {
            /** @description No Content */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Unauthorized */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_settings_list_recent_models: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RecentModelOut"][];
                };
            };
            /** @description Unauthorized */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_settings_save_recent_model: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["RecentModelSaveIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RecentModelOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Unauthorized */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_runners_api_runners_list_runners: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RunnerOut"][];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_runners_create_runner: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["RunnerCreateIn"];
            };
        };
        responses: {
            /** @description Created */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RunnerCreateOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_runners_inspect_lifecycle_operation: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                operation_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["OperationSummaryOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_runners_dispose_lifecycle_operation: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                operation_id: string;
                action: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["OperationReconciledOut"] | components["schemas"]["OperationRetriedOut"] | components["schemas"]["OperationReleasedOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_runners_delete_runner: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                runner_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description No Content */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_runners_update_runner: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                runner_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["RunnerUpdateIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RunnerOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_runners_get_runner_metrics_history: {
        parameters: {
            query?: {
                hours?: number;
            };
            header?: never;
            path: {
                runner_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RunnerSystemMetricsOut"][];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_runners_get_runner_metrics_latest: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                runner_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RunnerSystemMetricsOut"] | null;
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_runners_rotate_runner_token: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                runner_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RunnerCreateOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_runners_runner_storage: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                runner_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RunnerStorageOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_runners_refresh_runner_storage: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                runner_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Accepted */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["StorageRefreshOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_runners_start_runner_update: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                runner_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Accepted */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RunnerOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_scheduled_tasks_api_list_scheduled_tasks: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ScheduledTaskOut"][];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_scheduled_tasks_api_create_scheduled_task: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ScheduledTaskIn"];
            };
        };
        responses: {
            /** @description Created */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ScheduledTaskOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_scheduled_tasks_api_get_scheduled_task: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                task_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ScheduledTaskOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_scheduled_tasks_api_delete_scheduled_task: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                task_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description No Content */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_scheduled_tasks_api_patch_scheduled_task: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                task_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ScheduledTaskPatchIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ScheduledTaskOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_scheduled_tasks_api_run_scheduled_task: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                task_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Accepted */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ScheduledTaskRunOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_scheduled_tasks_api_list_scheduled_task_runs: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                task_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ScheduledTaskRunOut"][];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_plugins_api_list_skills: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["SkillOut"][];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_harness_api_settings_get_org_subagent_config: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["SubagentConfigOut"];
                };
            };
            /** @description Unauthorized */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_settings_save_org_subagent_config: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["SubagentConfigIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["SubagentConfigOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Unauthorized */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    config_urls_version: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["VersionOut"];
                };
            };
        };
    };
    apps_harness_api_voice_voice_settings_config: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["VoiceConfig"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Too Many Requests */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Bad Gateway */
            502: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Gateway Timeout */
            504: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_workspaces_list_workspaces: {
        parameters: {
            query?: {
                runner_id?: string | null;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WorkspaceOut"][];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_workspaces_create_workspace: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["WorkspaceCreateIn"];
            };
        };
        responses: {
            /** @description Accepted */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WorkspaceCreateOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_workspaces_get_workspace: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WorkspaceOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_workspaces_remove_workspace: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Accepted */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TaskOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_workspaces_update_workspace: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["WorkspaceUpdateIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WorkspaceUpdateOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_interactive_sessions_start_desktop: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["DesktopViewerIntentIn"];
            };
        };
        responses: {
            /** @description Accepted */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DesktopStartOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_interactive_sessions_desktop_clipboard_read: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: {
            content: {
                "application/json": components["schemas"]["DesktopClipboardReadIn"] | null;
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DesktopClipboardReadOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_interactive_sessions_desktop_clipboard_write: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["DesktopClipboardWriteIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DesktopClipboardReadOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_harness_api_logins_desktop_logins: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DesktopLoginsOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_harness_api_logins_fill_desktop_login: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["DesktopLoginFillIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DesktopLoginFillOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_interactive_sessions_release_desktop_control: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["DesktopViewerIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DesktopControlOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_interactive_sessions_renew_desktop: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["DesktopViewerIntentIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DesktopRenewOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_interactive_sessions_desktop_status: {
        parameters: {
            query?: {
                viewer_client_id?: string | null;
            };
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DesktopStatusOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_interactive_sessions_stop_desktop: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["DesktopViewerIntentIn"];
            };
        };
        responses: {
            /** @description Accepted */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DesktopStopOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_interactive_sessions_take_desktop_control: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["DesktopViewerIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DesktopControlOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_interactive_sessions_issue_desktop_ticket: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DesktopTicketOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_git_editor_file_content: {
        parameters: {
            query: {
                path: string;
            };
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    } | components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    } | components["schemas"]["ErrorOut"];
                };
            };
            /** @description Bad Gateway */
            502: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Service Unavailable */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Gateway Timeout */
            504: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    } | components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_git_save_editor_file_content: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["EditorFileWriteIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    } | components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    } | components["schemas"]["ErrorOut"];
                };
            };
            /** @description Bad Gateway */
            502: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Service Unavailable */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Gateway Timeout */
            504: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    } | components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_workspace_files_api_create_file_links: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["FileLinksIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["FileLinksOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Request Entity Too Large */
            413: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Service Unavailable */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_workspace_files_api_create_file_upload: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["FileUploadIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["FileUploadOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Request Entity Too Large */
            413: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Service Unavailable */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_harness_api_commit_messages_git_commit_message: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["GitCommitMessageIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["GitCommitMessageOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Bad Gateway */
            502: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Gateway Timeout */
            504: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_git_git_commit_details: {
        parameters: {
            query: {
                repo_path: string;
            };
            header?: never;
            path: {
                workspace_id: string;
                commit_hash: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    } | components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    } | components["schemas"]["ErrorOut"];
                };
            };
            /** @description Bad Gateway */
            502: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Service Unavailable */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Gateway Timeout */
            504: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    } | components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_git_git_file_content: {
        parameters: {
            query: {
                repo_path: string;
                path: string;
                revision?: string;
            };
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    } | components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    } | components["schemas"]["ErrorOut"];
                };
            };
            /** @description Bad Gateway */
            502: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Service Unavailable */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Gateway Timeout */
            504: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    } | components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_workspace_files_api_create_git_file_link: {
        parameters: {
            query: {
                repo_path: string;
                path: string;
                revision?: string;
            };
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["FileLinksOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Request Entity Too Large */
            413: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Service Unavailable */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_git_git_history: {
        parameters: {
            query: {
                repo_path: string;
                history_limit?: number;
                history_skip?: number;
                branch?: string | null;
            };
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    } | components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    } | components["schemas"]["ErrorOut"];
                };
            };
            /** @description Bad Gateway */
            502: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Service Unavailable */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Gateway Timeout */
            504: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    } | components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_git_git_operation: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["GitOperationIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    } | components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    } | components["schemas"]["ErrorOut"];
                };
            };
            /** @description Bad Gateway */
            502: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Service Unavailable */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Gateway Timeout */
            504: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    } | components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_git_git_repo: {
        parameters: {
            query: {
                repo_path: string;
            };
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    } | components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    } | components["schemas"]["ErrorOut"];
                };
            };
            /** @description Bad Gateway */
            502: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Service Unavailable */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Gateway Timeout */
            504: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    } | components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_git_git_repos: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    } | components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    } | components["schemas"]["ErrorOut"];
                };
            };
            /** @description Bad Gateway */
            502: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Service Unavailable */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Gateway Timeout */
            504: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    } | components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_harness_api_sessions_list_harness_sessions: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HarnessSessionOut"][];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_harness_api_sessions_create_harness_session: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["HarnessSessionCreateIn"];
            };
        };
        responses: {
            /** @description Created */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HarnessSessionOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    apps_runners_api_images_create_workspace_image_instance: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ImageInstanceCreateIn"];
            };
        };
        responses: {
            /** @description Accepted */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ImageInstanceCreateOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_workspace_plugins_list_plugin_settings: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WorkspacePluginSettingsOut"][];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_workspace_plugins_update_plugin_settings: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
                plugin_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["WorkspacePluginSettingsIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WorkspacePluginSettingsOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_workspace_plugins_list_plugin_setups: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WorkspacePluginSetupOut"][];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_workspace_plugins_rerun_plugin_setup: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
                plugin_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Accepted */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WorkspacePluginSetupOut"][];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_processes_list_processes: {
        parameters: {
            query?: {
                live?: boolean;
            };
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ProcessOut"][];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_processes_delete_process: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
                process_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description No Content */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_processes_restart_process: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
                process_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ProcessOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_processes_stop_process: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
                process_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ProcessOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_workspaces_recreate_workspace: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["WorkspaceRecreateIn"];
            };
        };
        responses: {
            /** @description Accepted */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WorkspaceRecreateOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_workspaces_resume_workspace: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Accepted */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TaskOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_workspaces_stop_workspace: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Accepted */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TaskOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_runners_api_interactive_sessions_start_terminal: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: {
            content: {
                "application/json": components["schemas"]["TerminalStartIn"] | null;
            };
        };
        responses: {
            /** @description Accepted */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TerminalStartOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_harness_api_logins_workspace_test_logins: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TestLoginsOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_harness_api_voice_voice_config: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["VoiceConfig"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Too Many Requests */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Bad Gateway */
            502: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Gateway Timeout */
            504: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_harness_api_voice_voice_recording: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["VoiceRecordingIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["VoiceRecordingOut"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Too Many Requests */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Bad Gateway */
            502: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Gateway Timeout */
            504: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
    apps_harness_api_voice_voice_transcribe: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["VoiceTranscribeIn"];
            };
        };
        responses: {
            /** @description OK */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["VoiceTranscript"];
                };
            };
            /** @description Bad Request */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Forbidden */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Not Found */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Conflict */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Too Many Requests */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Bad Gateway */
            502: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
            /** @description Gateway Timeout */
            504: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorOut"];
                };
            };
        };
    };
}
