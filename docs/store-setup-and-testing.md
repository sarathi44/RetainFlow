# RetainFlow: store setup and testing guide

RetainFlow has two sides:

- **Merchant (Frappe desk):** settings, customers, points history, reward codes,
  manual adjustments, dashboards. Only the merchant logs in here.
- **Shoppers (Shopify storefront):** a theme section shows each logged-in
  shopper their points, tier, progress, perks, reward codes and history, and
  lets them redeem points and save their birthday. Shoppers never see Frappe.

```
Shopify ──webhooks / sync──▶ RetainFlow (Frappe) ──metafields, tags, discount codes──▶ Shopify
   ▲                                   ▲
   └── theme section ── /apps/retainflow (App Proxy, signed by Shopify) ──┘
```

## 1. Prepare RetainFlow

```bash
cd ~/frappe/frappe-bench-16/apps/retainflow && git pull
cd ~/frappe/frappe-bench-16
bench start                                   # keep running in its own terminal
bench --site retainflow.local migrate
```

## 2. Give Shopify a URL for this site

Shopify must reach Frappe for the App Proxy (storefront redemption) and
webhooks (real-time updates). In development use a tunnel that rewrites the
Host header to the site name:

```bash
ngrok http 8000 --host-header=retainflow.local
# or: cloudflared tunnel --url http://localhost:8000 --http-host-header retainflow.local
```

Copy the `https://….ngrok-free.app` URL. A free ngrok URL changes on every
restart. When it changes, update it in the three places listed in step 3,
step 4 and the "Register Webhooks" button.

## 3. Configure the Shopify app (Dev Dashboard)

Open the app whose Client ID/secret are in Shopify Settings, create a new
version, release it, and approve the update in the store:

| Setting | Value |
|---|---|
| **Access scopes** | `read_customers, write_customers, read_orders, read_all_orders, read_products, read_discounts, write_discounts` |
| **App proxy** | Subpath prefix `apps`, subpath `retainflow`, Proxy URL `https://<tunnel>/api/method/retainflow.storefront.proxy` |
| **Protected customer data** | Request access to customer data (name, email). It is needed for customer and order data and webhooks. |

Why each scope:
- `write_customers`: tier tags and the points/summary metafields.
- `write_discounts`: reward codes.
- `read_all_orders`: orders older than 60 days. Without it the first import
  only sees the last 60 days.

> The app currently has only read scopes. Pushing loyalty data to Shopify and
> issuing reward codes will fail with "access denied" until the new scopes are
> approved.

## 4. Configure RetainFlow (desk)

**Shopify Settings**
1. Test Connection.
2. Public Site URL = the tunnel URL. Tick **Enable Storefront Redemption (App Proxy)**.
3. Tick **Push Loyalty to Shopify**. This pushes every customer once.
4. Save, then click **Storefront → Register Webhooks**. Webhook Status should
   say `6/6 subscribed`.
5. Run Sync Customers, then Sync Orders. Tick Enable Periodic Sync as a
   safety net for missed webhooks.

**Loyalty Settings**
- Earning: points per unit of spend and the program start date.
- **Rewards**: three starter rewards were created (free shipping 300,
  $5 off 500, 10% off 900). Edit them freely; customers see them on the
  storefront. Set code validity in days, and choose whether points come back
  when a code expires.
- **Customer Emails** are off by default. To test them, set up an outgoing
  Email Account in Frappe (for local testing a catcher such as Mailpit works),
  then tick Send Customer Emails. Edit the wording in the Email Templates
  named `RetainFlow - …`.

**Tier Perks**: multiplier, free shipping, early access, birthday bonus and
support per tier. Each tier has a Shopify tag (e.g. `rf-tier-gold`).

### Making tier perks real in Shopify

RetainFlow tags each customer with their tier. Use the tags in Shopify:
- **Free shipping for Gold:** Discounts → Create → Free shipping →
  *Automatic*, eligibility *Specific customer segments*. Use a segment such
  as `customer_tags CONTAINS 'rf-tier-gold'`.
- **Early access:** a password-protected or tag-gated collection/page for
  `rf-tier-gold`. Many themes and apps support tag gating.
- **Priority support:** filter customers by tag in your help desk.
- **Points multiplier and birthday bonus:** RetainFlow applies these itself.

## 5. Add the storefront section to your theme

1. Desk: Shopify Settings → **Storefront → Storefront Theme Files**.
2. Shopify admin → Online Store → Themes → … → **Edit code**:
   - Sections → Add a new section `retainflow-loyalty` and paste the section code.
   - Snippets → Add a new snippet `retainflow-points-badge` and paste the badge code.
3. Online Store → Pages → Add page **Rewards** (handle `rewards`).
4. Theme editor → choose the Rewards page (or create a page template for it) →
   **Add section → RetainFlow Loyalty** → Save.
5. Optional header badge: in `sections/header.liquid` add
   `{% render 'retainflow-points-badge', link: '/pages/rewards' %}`.

The section reads the `retainflow.summary` customer metafield, so it works
even when the tunnel is down. With storefront redemption on, it also loads
live data and history and shows the Redeem buttons and the birthday form.

## 6. Test scenarios

Use a development store with test payments (the Bogus Gateway, or Shopify
Payments in test mode). Create a customer account on the storefront and stay
logged in as that customer.

| # | Do this | Expect |
|---|---|---|
| 1 | Open `/pages/rewards` logged out | "Sign in to see your points" + how it works |
| 2 | Log in, open `/pages/rewards` | 0 points, entry tier, progress bar, rewards marked "N more points needed" |
| 3 | Place an order and pay | Within seconds (webhook) or at the next sync: the Frappe customer has an **Earn** entry. The storefront shows the points and history, the customer in Shopify admin has the tier tag and `retainflow.*` metafields, and a "points earned" email is sent if emails are on. |
| 4 | Desk: customer → **Loyalty → Adjust Points** +1000, reason "Test" | Storefront balance +1000, history shows "Adjustment · Test" |
| 5 | Storefront: **Redeem** "$5 off" | Code appears under "Your reward codes" and the balance drops by 500. Shopify admin → Discounts lists it with usage limit 1, for this customer only. |
| 6 | Checkout with that code | Discount applies. Log in as another customer: the code is rejected. |
| 7 | After the order syncs | Desk → Reward Codes: status **Used**, linked to the order. The code leaves the storefront list. |
| 8 | Shopify admin: refund part of an order | **Order Adjustment** entry ("Order partly refunded"); points and spend drop. If spend falls below a threshold, the tier stays until the tier review. |
| 9 | Shopify admin: cancel an order | Points from that order go to 0 |
| 10 | Desk: customer → **Loyalty → Issue Reward** | Code shown to you, the email sent, and the code visible on the storefront |
| 11 | Desk: an Issued code → **Cancel Code and Return Points** | Discount deactivated in Shopify, points back |
| 12 | Raise orders past the next tier threshold | Tier moves up at once, the tag changes in Shopify, the perks list changes on the storefront, and a tier-upgrade email is sent |
| 13 | Storefront: save a birthday | Form disappears ("Birthday saved"). The desk customer shows the Birthday. |
| 14 | Simulate the birthday (below) | **Birthday Bonus** entry with the tier's points, and the email |
| 15 | Simulate expiry (below) | Code **Expired**, points returned (if enabled) |
| 16 | Workspace **Retainflow** | Loyalty Members, Points Outstanding, Points Redeemed, Reward Codes Used, Points Earned chart |

Run the daily jobs on demand instead of waiting:

```bash
# birthday bonus for a given day (set a birthday that matches first)
bench --site retainflow.local execute retainflow.loyalty.award_birthday_bonuses --kwargs "{'today': '2026-12-15'}"
# expire codes (first set Expires On in the past on a Loyalty Reward, e.g. via System Console)
bench --site retainflow.local execute retainflow.rewards.expire_rewards
# tier review / downgrade warnings, and "almost there" emails
bench --site retainflow.local execute retainflow.loyalty.run_tier_review
bench --site retainflow.local execute retainflow.loyalty.send_nudges
# everything the scheduler runs daily
bench --site retainflow.local execute retainflow.tasks.daily
```

## 7. Troubleshooting

| Symptom | Look at |
|---|---|
| Storefront shows old numbers | Shopify Customer → *Shopify Write-back*: Last Push Error. Is Push Loyalty to Shopify on? |
| "access denied" errors | The scopes in step 3 are not approved yet |
| Redeem button missing | Enable Storefront Redemption is off, or the section's App Proxy path differs from the app's |
| Redeem says "could not be created" | Error Log → "RetainFlow reward code failed". Usually the `write_discounts` scope is missing. Points were returned. |
| Proxy returns 403 | The Proxy URL or client secret doesn't match. Requests must come through `/apps/retainflow` on the shop domain. |
| Orders appear only after the hourly sync | Webhooks not registered or the tunnel URL changed: Register Webhooks again |
| No emails | Send Customer Emails off, no default outgoing Email Account, or the customer has no email. Check Email Queue and Error Log. |
| Old orders missing | `read_all_orders` scope. Then re-import everything: `bench --site retainflow.local execute frappe.db.set_single_value --args "['Shopify Settings', 'last_sync_time', None]"` and Sync Orders again. |
