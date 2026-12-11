# Account Factory Tutorial - GPT MCP Server

This comprehensive tutorial covers setting up ChatGPT accounts with the GPT MCP Server, including AtomicMail integration, persistent profiles, and pool configuration.

## 📋 Overview

- **Part 1**: Create AtomicMail account for receiving verification codes
- **Part 2**: Bulk-create ChatGPT accounts using factory scripts
- **Part 3**: Set up persistent Chrome profiles per account
- **Part 4**: Live login with email OTP code
- **Part 5**: Configure account pool and auto-switch behavior
- **Part 6**: Verify functionality and troubleshoot

---

## 📧 Part 1: AtomicMail Account Creation

### Step 1: Sign Up for AtomicMail

1. **Visit AtomicMail**
   ```
   https://atomicmail.io
   ```

2. **Create Account**
   - Click "Sign Up" or "Create Account"
   - Use a personal email address (not the one you'll use for ChatGPT)
   - Complete verification process
   - Note your login credentials securely

3. **Configure Inbox**
   - Log in to your AtomicMail account
   - Navigate to inbox settings
   - Ensure inbox is ready to receive emails
   - Test by sending a test email to your AtomicMail address

### Step 2: Save AtomicMail Credentials

**Important**: Never print AtomicMail credentials in logs or chat. Store them securely:

```bash
# Set environment variables for the factory
export ATOMICMAIL_USER="your_atomicmail@example.com"
export ATOMICMAIL_PASSWORD="your_secure_password"
export GPT_VAULT_HANDLE="your_vault_handle"  # Optional: for Hermes vault integration
```

---

## 🏭 Part 2: Bulk ChatGPT Account Creation

### Step 1: Prepare Factory Environment

```bash
# Navigate to your gpt-mcp directory
cd /path/to/gpt-mcp

# Create output directories
mkdir -p out profiles docs

# Set environment variables
export GPT_MCP_HOME=$(pwd)
export GPT_OUT_DIR=$(pwd)/out
export GPT_PROFILE_ROOT=$(pwd)/profiles
export ATOMICMAIL_USER="your_atomicmail@example.com"
export GPT_VAULT_HANDLE="your_vault_handle"
```

### Step 2: Account Variants Strategy

The factory creates multiple account variants by moving dots in the email local-part:

**Batch 1 (run_accounts.py):**
- `example.example@atomicmail.io`
- `example.omidai@atomicmail.io`
- `exampleo.midai@atomicmail.io`
- `exampleom.idai@atomicmail.io`
- `exampleomid.ai@atomicmail.io`

**Batch 2 (run_accounts_batch2.py):**
- `m.exampleexample@atomicmail.io`
- `example.idexample@atomicmail.io`
- `exampleka.mangaexampleai@atomicmail.io`
- `examplekamanga.exampleai@atomicmail.io`
- `exampleomi.dai@atomicmail.io`

### Step 3: Run Account Factory

**For Batch 1:**
```bash
.venv/bin/python run_accounts.py
```

**For Batch 2:**
```bash
.venv/bin/python run_accounts_batch2.py
```

### Step 4: Factory Process Details

The factory follows this flow for each account:

1. **AtomicMail Login**
   - Opens AtomicMail inbox
   - Logs in with saved credentials
   - Handles Turnstile if present

2. **ChatGPT Account Creation**
   - Navigates to ChatGPT sign-up
   - Enters variant email
   - Waits for verification code
   - Enters code from AtomicMail inbox
   - Sets password (generated and saved to vault)
   - Enters profile information (age 35, Iranian names)

3. **Profile Setup**
   - Saves `storage_state.json` for persistence
   - Creates dedicated profile directory
   - Updates pool registry

### Step 5: Monitor Progress

The factory logs progress to:
- `accounts/PROGRESS.log` (Batch 1)
- `accounts-batch2/PROGRESS.log` (Batch 2)

Monitor with:
```bash
tail -f accounts-batch2/PROGRESS.log
```

---

## 🗂️ Part 3: Persistent Chrome Profiles

### Step 1: Profile Architecture

**Critical Rule**: One profile per account, never shared.

```
profiles/
├── example-example/      # Account 1
│   ├── Default/
│   │   ├── Cookies
│   │   └── ...
│   └── .seeded-from-storage
├── example-omidai/      # Account 2
│   ├── Default/
│   └── .seeded-from-storage
└── ...
```

### Step 2: Profile Seeding

Each account's profile is seeded with `storage_state.json`:

```python
def profile_ready(acct: dict) -> bool:
    return _seed_flag(profile_dir_for(acct)).exists()
```

### Step 3: Profile Management

- **Never share profiles** between accounts
- **Always use dedicated directories** per email slug
- **Check profile readiness** before using account

---

## 🔐 Part 4: Live Login with OTP

### Step 1: Verify Account Status

Check if account needs login:
```bash
.venv/bin/python test_client.py check your_account@example.com
```

### Step 2: Manual Login Process

If account shows `needs_login`:

1. **Open Account Profile**
   ```bash
   google-chrome --user-data-dir=profiles/your-account-slug
   ```

2. **Navigate to ChatGPT**
   - Go to `https://chatgpt.com`
   - You should see login prompt

3. **Enter Credentials**
   - Email: your variant email
   - Password: (retrieved from vault or factory logs)

4. **Handle OTP if Required**
   - Check AtomicMail for code
   - Enter code promptly

5. **Complete Profile Setup**
   - Enter age/birthdate if prompted
   - Enter name if prompted
   - Verify logged-in state

### Step 3: Save Session State

After successful login:
```python
# In Python or browser console
await page.context.storage_state(path="storage_state.json")
```

Update pool registry with new `storage_state` path.

---

## 📊 Part 5: Pool Configuration & Auto-Switch

### Step 1: Understand Pool Schema

```json
{
  "accounts": [
    {
      "email": "account1@example.com",
      "batch": 1,
      "storage_state": "docs/account1/storage_state.json",
      "profile_dir": "profiles/account1-slug",
      "status": "healthy|limited|cooldown",
      "last_limit_at": null,
      "cooldown_until": null,
      "last_limit_reason": null
    }
  ]
}
```

### Step 2: Configure Pool

Update `docs/pool.example.json` with your accounts:

```json
{
  "accounts": [
    {
      "email": "example1@example.com",
      "batch": 1,
      "storage_state": "docs/example1/storage_state.json",
      "profile_dir": "profiles/example1",
      "status": "healthy",
      "last_limit_at": null,
      "cooldown_until": null,
      "last_limit_reason": null
    },
    {
      "email": "example2@example.com",
      "batch": 2,
      "storage_state": "docs/example2/storage_state.json",
      "profile_dir": "profiles/example2",
      "status": "healthy",
      "last_limit_at": null,
      "cooldown_until": null,
      "last_limit_reason": null
    }
  ]
}
```

### Step 3: Auto-Switch Behavior

**When an account hits a limit:**
1. Status changes to `limited` or `cooldown`
2. `cooldown_until` is set (current time + cooldown period)
3. Same request retries on next healthy account
4. Round-robin rotation continues

**Limit signals include:**
- "usage limit"
- "you've reached your limit"
- "rate limit"
- "too many attempts"
- "quota"
- "429" status code

---

## ✅ Part 6: Verification & Testing

### Step 1: Check Pool Status

```bash
.venv/bin/python test_client.py pool
```

Expected output:
```
Pool Status:
- Total accounts: 2
- Healthy: 2
- Limited: 0
- Cooldown: 0
```

### Step 2: Verify Login

```bash
.venv/bin/python test_client.py check example1@example.com
```

Should return `logged_in: true` for healthy accounts.

### Step 3: Test Generation

**Test without references:**
```bash
.venv/bin/python test_client.py gen-noref
```

**Test with reference locking:**
```bash
.venv/bin/python test_client.py gen-lock
```

### Step 4: Verify Output

Check output directory:
```bash
ls -la out/
```

Each successful generation creates:
- `image.jpg` - The generated image
- `image.jpg.meta.json` - Metadata with account, seed, references

### Step 5: Reference-Locked Scene Test

```bash
.venv/bin/python test_client.py gen-lock
```

Verify:
- Character reference is locked (exact identity)
- Flag references are pixel-exact
- No approximation or redesign

---

## 🔧 Troubleshooting

### Common Issues

#### 1. "Just a moment..." / Turnstile
- **Cause**: Cold profile or session expired
- **Solution**: Complete full login flow in persistent profile
- **Prevention**: Keep profiles warm and regularly check login status

#### 2. "composer not found"
- **Cause**: Not properly logged in
- **Solution**: Run `gpt_check_login` and re-authenticate if needed
- **Check**: Look for composer selectors in DOM

#### 3. Account shows "needs_login"
- **Cause**: `storage_state.json` missing or invalid
- **Solution**: Re-login and save fresh session state
- **Update**: Pool registry with new `storage_state` path

#### 4. Generation fails with "no healthy accounts"
- **Cause**: All accounts in cooldown or limited
- **Solution**: Wait for cooldown periods to expire
- **Check**: Pool status for cooldown_until times

#### 5. Reference attachment fails
- **Cause**: Reference files missing or not found
- **Solution**: Ensure reference images exist at specified paths
- **Check**: File paths in environment variables

### Debug Mode

Enable detailed logging:
```bash
export GPT_DEBUG=1
export GPT_LOG_LEVEL=DEBUG
.venv/bin/python server.py
```

### Profile Recovery

If profiles become corrupted:
```bash
# Backup corrupted profile
mv profiles/account-slug profiles/account-slug.backup

# Remove seed flag
rm -f profiles/account-slug/.seeded-from-storage

# Account will be recreated on next use
```

---

## 📈 Best Practices

### Security
- **Never print passwords or OTP codes**
- **Use environment variables** for sensitive data
- **Regular vault backups** for password storage
- **Monitor login attempts** for suspicious activity

### Performance
- **One browser at a time** on small VPS
- **Profile warm-up** before heavy usage
- **Cooldown management** to avoid rate limiting
- **Regular pool status checks** before generation

### Maintenance
- **Monitor pool.json** for account health
- **Update storage_state** after login changes
- **Clean up old probes** directory periodically
- **Backup important files** regularly

### Account Rotation
- **Distribute usage** across all accounts
- **Watch for limit signals** and adjust usage
- **Keep some accounts in reserve** for emergencies
- **Regular login checks** to maintain session validity

---

## 🚀 Next Steps

1. **Integration**: Connect MCP server to your preferred client
2. **Automation**: Set up scheduled account health checks
3. **Monitoring**: Implement usage tracking and alerting
4. **Scaling**: Add more accounts as usage grows
5. **Optimization**: Fine-tune timeouts and cooldown periods

For advanced configuration and troubleshooting, refer to the main [README.md](README.md) and [server.py](server.py) documentation.