# BRIXBY v3.1 — Test Credentials

## Admin Token

- **Token**: `brixby-admin-dev-2026`
- Capabilities: all 14 (full admin access)

## Mod Token

- **Token**: `brixby-mod-dev-2026`
- Capabilities: view_devices, scan_network, block_devices, allow_devices, rename_devices, view_ha, control_ha, chat, use_voice, view_logs
- Blocked from: configure_integrations, backup_restore, shutdown_services, manage_profiles — these are admin-only and enforced server-side

## Limited Profile

No login required. Used internally by the Alexa skill, HA webhooks when no explicit profile is specified, and any unauthenticated inbound integration.

Default capabilities: view_devices, view_ha, chat, use_voice. An admin can change these from the Profiles page.

## HA Webhook Token

Used for the `X-Brixby-Token` header on `/api/ha/webhook/*` endpoints.

Auto-generated on first-run setup, rotatable from the admin panel.

Fetch it:
```bash
curl -H "Authorization: Bearer brixby-admin-dev-2026" $API/api/admin/ha/webhook-info
```

Or check directly:
```bash
mongosh --quiet brixby --eval 'db.state.findOne({}).ha_webhook_token'
```

## Persistence

Both tokens survive backend restarts. Stored in MongoDB at `mongodb://localhost:27017`, db `brixby`, collection `state`.

To wipe and reset:
```bash
mongosh brixby --eval 'db.state.deleteMany({}); db.events.deleteMany({})'
```

## Logging In

The dashboard login accepts either the admin or mod token. The server determines the profile via `resolve_profile()`. Limited-profile users never see a login form.
