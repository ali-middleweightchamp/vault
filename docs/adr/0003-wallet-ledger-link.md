# 0003 — Связь кошелька и счёта ledger

**Date:** 2026-12-14
**Status:** accepted

## Context
Нужно связать кошелёк пользователя со счётом в ledger.

## Decision
Ссылка хранится в `wallets.ledger_account_id`. В `ledger_accounts` нет `user_id`.

## Rationale
- Зависимость идёт в одну сторону: `wallets → ledger`.
- Служебные счета (`fees`, `external`, `suspense`) не имеют владельца.

## Consequences
- Чтобы найти счёт пользователя, нужно идти через `wallets`.
- `ledger` можно тестировать без пользователей и кошельков.
