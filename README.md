### Retainflow

Loyalty program for Shopify stores, run from Frappe by the merchant.

- Syncs customers, orders and products from Shopify (webhooks plus scheduled sync).
- Points on paid orders, adjusted automatically on refunds and cancellations.
- VIP tiers with multipliers and perks, requalification and grace periods.
- Points redeemed for single-use, customer-locked Shopify discount codes.
- Birthday bonus, manual adjustments, and customer emails.
- Shoppers see everything on the storefront through a theme section, customer
  metafields and the Shopify App Proxy. Shoppers never log into Frappe.

Setup and test guide: [docs/store-setup-and-testing.md](docs/store-setup-and-testing.md)

### Installation

You can install this app using the [bench](https://github.com/frappe/bench) CLI:

```bash
cd $PATH_TO_YOUR_BENCH
bench get-app $URL_OF_THIS_REPO --branch version-16
bench install-app retainflow
```

### Contributing

This app uses `pre-commit` for code formatting and linting. Please [install pre-commit](https://pre-commit.com/#installation) and enable it for this repository:

```bash
cd apps/retainflow
pre-commit install
```

Pre-commit is configured to use the following tools for checking and formatting your code:

- ruff
- eslint
- prettier
- pyupgrade

### License

mit
