# TyresVision QA Test Cases

Login, Registration, Cart, Checkout and all payment gateways (COD, Stripe, Tabby, Tamara, TotalPay).

## Setup

| Item | Value |
|---|---|
| Site (QA) | https://qa.tyresvision.com (browser Basic Auth: ask the dev team) |
| Admin | /visionadmin > Klever Settings > Payment Gateways |
| Guest test emails | Use `zz-test-...@example.com` so test orders are easy to clean up |
| Before testing | Every gateway: API Mode = Test, keys saved, Enabled = Yes, New Order Status = Processing |
| Status values | Pass / Fail / Blocked / Not Run |

### Gateway test data

| Gateway | Test data |
|---|---|
| Stripe | `4242 4242 4242 4242` success · `4000 0000 0000 0002` declined · `4000 0000 0000 9995` no funds · `4000 0025 0000 3155` 3D Secure. Any future expiry (12/34), any CVC (123) |
| Tabby | `otp.success@tabby.ai` / `+971 500000001` = approved · `otp.rejected@tabby.ai` / `+971 500000002` = rejected · OTP `8888` · Merchant Code `tyrescart_uae` |
| Tamara | Sandbox test phone + OTP from the Tamara partner portal |
| TotalPay | Sandbox success / decline cards from the TotalPay merchant portal |

---

## 1. Login (26)

| ID | Scenario | Steps / Data | Expected Result | Priority | Status |
|---|---|---|---|---|---|
| LOG-001 | Open login page | Open /login | Email, Password, Remember me, Sign in, Forgot password, Create account link (Google button if set up) | High | |
| LOG-002 | Valid login | Registered email + password → Sign in | Signed in, sent to home (or ?next page); /account opens | High | |
| LOG-003 | Email in capitals | `TEST@EXAMPLE.COM` | Login works | Medium | |
| LOG-004 | Wrong password | Right email, wrong password | "Incorrect email or password." | High | |
| LOG-005 | Unknown email | `nobody123@example.com` | Same "Incorrect email or password." (does not reveal if the email exists) | High | |
| LOG-006 | Empty fields | Click Sign in with both fields empty | Not sent; required errors shown | Medium | |
| LOG-007 | Lock after 5 wrong tries | Wrong password ×5, then the right one | "Too many attempts. Try again in 15 minutes, or reset your password." Right password also refused | High | |
| LOG-008 | Remember me ON | Log in ticked, close browser, reopen | Still signed in (7 days) | Medium | |
| LOG-009 | Remember me OFF | Log in unticked, close browser, reopen | Signed out | Medium | |
| LOG-010 | Redirect after login | /login?next=/account → log in | Lands on /account | Medium | |
| LOG-011 | Outside redirect blocked | /login?next=https://google.com → log in | Stays on TyresVision (home) | High | |
| LOG-012 | Login page while signed in | Open /login | Redirects home | Low | |
| LOG-013 | Old login URL | /account/login | Redirects to /login | Low | |
| LOG-014 | Logout | Click Sign out | Signed out; /account goes to login | High | |
| LOG-015 | Google-only account | Email + any password | "This account uses Google. Use Sign in with Google." | Medium | |
| LOG-016 | Sign in with Google | Google button → choose account | Back on the site signed in | Medium | |
| LOG-017 | Session expired | Clear cookies in another tab, then Sign in | "Your session expired. Refresh the page and try again." | Low | |
| LOG-018 | Forgot password (registered) | Forgot password → email | "If an account exists for that email, we have sent a link..." + email arrives | High | |
| LOG-019 | Forgot password (unknown) | Unknown email | Same message, no email sent | Medium | |
| LOG-020 | Forgot password (bad email) | `abc` | "Enter a valid email address." | Low | |
| LOG-021 | Forgot twice within 60 s | Submit twice | Only ONE email | Low | |
| LOG-022 | Reset password | Open link, new password `Test1234` | Changed and signed in; old password fails, new works | High | |
| LOG-023 | Reset link used twice | Open the same link again | "This reset link has expired or was already used. Ask for a new one." | Medium | |
| LOG-024 | Reset link expired | Open after 30 min | Link shown as expired | Medium | |
| LOG-025 | Reset weak password | `abcdefgh` / `1234567` | "Use letters and at least one number." / "Use at least 8 characters." | Medium | |
| LOG-026 | Reset ends the lock | Locked → reset → log in | Login works at once | Low | |

## 2. Registration (20)

| ID | Scenario | Steps / Data | Expected Result | Priority | Status |
|---|---|---|---|---|---|
| REG-001 | Open /register | Open page | First/Last name, Email, Phone + code, Country, Street, City, State, Password, Confirm, Newsletter | High | |
| REG-002 | Register valid | Test / User / `qa.user+1@example.com` / `501234567` / UAE / address / `Test1234` | Account created, signed in; My Account shows details | High | |
| REG-003 | Duplicate email | Existing email | "An account with this email already exists. Sign in instead." | High | |
| REG-004 | Email linked to Google | Google account email | "This email is linked to Google. Use Sign in with Google." | Low | |
| REG-005 | First name empty | Leave empty | "Enter your first name." | Medium | |
| REG-006 | Last name empty | Leave empty | "Enter your last name." | Medium | |
| REG-007 | Invalid email | `test@`, `test@x`, `test.com` | "Enter a valid email address." | High | |
| REG-008 | Password too short | `Ab12` | "Use at least 8 characters." | High | |
| REG-009 | Password without number | `abcdefgh` | "Use letters and at least one number." | Medium | |
| REG-010 | Passwords don't match | `Test1234` / `Test12345` | "The two passwords don't match." | High | |
| REG-011 | UAE mobile formats | `501234567`, `0501234567`, `971501234567` | All accepted, saved as +971 501234567 | Medium | |
| REG-012 | Bad UAE mobile | `41234567`, `60123456`, `5012` | "Enter a UAE mobile number, e.g. 5XXXXXXXX." | High | |
| REG-013 | GCC phone | +966 `512345678` | Accepted; <7 or >10 digits → "Enter a valid phone number." | Low | |
| REG-014 | Address empty | Street / City / State empty | "Enter your street address." / "Enter your city." / "Enter your state / province." | Medium | |
| REG-015 | Newsletter | Tick and register | My Account shows subscribed | Low | |
| REG-016 | /register while signed in | Open /register | Redirects home | Low | |
| REG-017 | Create account in cart | Contact step → Create an Account | Created, signed in, fields filled | High | |
| REG-018 | Sign in from cart | Contact step → Sign in | "Signed in as ..."; fields filled; cart kept | High | |
| REG-019 | Continue as guest | Contact step → Continue as guest | Order can be placed without an account | High | |
| REG-020 | Script in name | First name `<script>alert(1)</script>` | Saved as plain text; no popup in My Account / admin / emails | Medium | |

## 3. Cart (15)

| ID | Scenario | Steps / Data | Expected Result | Priority | Status |
|---|---|---|---|---|---|
| CRT-001 | Add from product page | Qty 4 → Add to cart | Drawer opens with line (name, size, price, qty); header count 4 | High | |
| CRT-002 | Add from listing | Add to cart on a card | Tyre added | High | |
| CRT-003 | Same tyre twice | Add again | Qty goes up, no second line | Medium | |
| CRT-004 | Change quantity | + / − | Line total, subtotal, VAT, total update | High | |
| CRT-005 | Remove tyre | Click remove | Line removed; empty cart message when empty | High | |
| CRT-006 | Cart after refresh | Refresh / other page | Cart unchanged | High | |
| CRT-007 | Buy 3 Get 1 Free | Qty 4 | Pays for 3, savings line correct | High | |
| CRT-008 | Buy 2 Get 2 Free | Qty 4 | Pays for 2, savings line correct | High | |
| CRT-009 | Above stock | Qty 4 when 2 left → place order | "Only 2 left of <tyre>. Lower the quantity and try again." | Medium | |
| CRT-010 | Tyre made unavailable | Disable in admin → place order | "A tyre in your cart is no longer available. Remove it and try again." | Medium | |
| CRT-011 | Price changed | Change price in admin → place order | "Some prices or offers in your cart have changed..."; new price shown; no order | High | |
| CRT-012 | More than 20 tyres | 21 different tyres | "An order can have up to 20 different tyres." | Low | |
| CRT-013 | Continue shopping | Click it | Drawer closes, cart kept | Low | |
| CRT-014 | Totals and VAT | 4 × AED 444 | Subtotal, discount, fee, total correct; 5% VAT included | High | |
| CRT-015 | Mobile view | 375px | Fits, no sideways scroll, buttons reachable | Medium | |

## 4. Checkout (20)

| ID | Scenario | Steps / Data | Expected Result | Priority | Status |
|---|---|---|---|---|---|
| CHK-001 | Install at Outlet | Partner + tomorrow + 11:00 AM - 01:00 PM | Saved, Next → Contact | High | |
| CHK-002 | Mobile Van | Partner, date, slot | Saved; van address required on Contact | High | |
| CHK-003 | Delivery without fitment | Choose it | No partner/date/slot; address required | High | |
| CHK-004 | No fitting option | Click Next | "Choose how you want your tyres fitted." | Medium | |
| CHK-005 | Today / past date | Pick today or past | "Choose a fitting date from tomorrow onwards." (max 60 days ahead) | Medium | |
| CHK-006 | No time slot | Date only | "Choose a time slot." | Medium | |
| CHK-007 | Valid contact | `zz-test-qa@example.com`, `501234567`, Dubai | Goes to Confirm | High | |
| CHK-008 | Contact errors | Bad email, phone `1234`, no city | Error under each field (email / UAE mobile / "Select your city.") | High | |
| CHK-009 | Short address | `abc` with Van / Delivery | "Enter the address where the van should come." / "Enter your delivery address." | Medium | |
| CHK-010 | Company + TRN | TRN `123456789012345` | Accepted; no name → "Enter the company name."; not 15 digits → "A TRN has 15 digits." | Low | |
| CHK-011 | Vehicle info | Toyota / Camry / 2022 / Dubai A 12345 | Shown on Confirm and in admin order | Low | |
| CHK-012 | Signed-in customer | Open Contact | Filled from account | Medium | |
| CHK-013 | Confirm Edit links | Click each Edit | Opens right step, data kept | Medium | |
| CHK-014 | T&Cs not ticked | Place order | "Please read and agree to the T&Cs to place your order." | High | |
| CHK-015 | Double-click Place order | Click twice fast | Only ONE order | High | |
| CHK-016 | Too many orders | 6 orders in 10 min | "Too many orders from this connection. Please call or WhatsApp us." | Low | |
| CHK-017 | Success page in another browser | Open /checkout/success/<number> signed out | Not shown | High | |
| CHK-018 | Receipt | Print receipt | Print dialog, lines and totals correct | Low | |
| CHK-019 | Order in My Account | /account → Orders | Number, date, total, status listed | High | |
| CHK-020 | Order in admin | VisionAdmin → Orders | Customer, tyres, fitting, payment, totals, history correct | High | |

## 5. Payment Methods (5)

| ID | Scenario | Steps / Data | Expected Result | Priority | Status |
|---|---|---|---|---|---|
| PAY-001 | Methods list | Cart AED 1,776 → Payment Method | COD, Tamara, Tabby, Card (Stripe / TotalPay) in admin sort order with title + logo | High | |
| PAY-002 | Method disabled | Disable in admin, reload cart | Not listed | High | |
| PAY-003 | Min / Max total | Cart below min, then above max | Hidden outside the range, shown inside | Medium | |
| PAY-004 | Tabby / Tamara note | Select each | "4 interest-free payments of AED 444.00. No fees." + widget | Medium | |
| PAY-005 | No keys on the page | DevTools → payment-methods response | No secret keys (only public key / merchant code) | High | |

## 6. Cash on Delivery (5)

| ID | Scenario | Steps / Data | Expected Result | Priority | Status |
|---|---|---|---|---|---|
| COD-001 | COD order | Outlet, Dubai, COD → Place order | Success page, email sent, cart emptied | High | |
| COD-002 | COD fee | COD charge AED 20 in admin | Fee line shown and added; same total in admin + email | High | |
| COD-003 | COD off for fitting option | COD "for Delivery" off → choose Delivery | COD not shown | Medium | |
| COD-004 | COD specific cities | Cities = Dubai → choose Sharjah | COD not shown (shown for Dubai) | Medium | |
| COD-005 | COD disabled for SKU | Block the tyre SKU | COD not shown; forcing → "Cash on Delivery is not available for this order..." | Medium | |

## 7. Stripe (7)

| ID | Scenario | Steps / Data | Expected Result | Priority | Status |
|---|---|---|---|---|---|
| STR-001 | Successful card | `4242 4242 4242 4242`, 12/34, 123 | "Payment successful" by card, AED; status Processing; one email; cart emptied | High | |
| STR-002 | Declined card | `4000 0000 0000 0002` | "Your card was declined"; order not paid | High | |
| STR-003 | Insufficient funds | `4000 0000 0000 9995` | Declined; not paid | Medium | |
| STR-004 | 3D Secure | `4000 0025 0000 3155` → Complete | Paid; failed challenge → not paid | High | |
| STR-005 | Cancel / Back | ← on Stripe page | "Payment cancelled"; order cancelled; cart kept | High | |
| STR-006 | Currency | Check Stripe page | AED only (no INR / other) | Medium | |
| STR-007 | Webhook | Pay, close browser before return | Order still becomes paid in admin | Medium | |

## 8. Tabby (6)

| ID | Scenario | Steps / Data | Expected Result | Priority | Status |
|---|---|---|---|---|---|
| TBY-001 | Approved | `otp.success@tabby.ai`, `+971 500000001`, OTP `8888` | "Payment successful – 4 interest-free payments"; paid; one email; cart emptied | High | |
| TBY-002 | Rejected | `otp.rejected@tabby.ai`, `+971 500000002` | "Payment failed"; order cancelled; cart kept | High | |
| TBY-003 | Hide if not available | Setting ON + rejected email | Tabby disappears from list | Medium | |
| TBY-004 | Cancel | Back to store on Tabby | "Payment cancelled"; cancelled; cart kept | High | |
| TBY-005 | Wrong keys | Wrong Merchant Code in admin | "Tabby is not available right now. Please choose another payment method." | Medium | |
| TBY-006 | Card widget | Description = Promo card | Tabby card under the method with AED amount | Low | |

## 9. Tamara (6)

| ID | Scenario | Steps / Data | Expected Result | Priority | Status |
|---|---|---|---|---|---|
| TMR-001 | Approved | Tamara test customer + OTP | "Payment successful – 4 interest-free payments"; status Processing; one email; cart emptied | High | |
| TMR-002 | Declined | Decline on Tamara | "Payment failed"; cancelled; cart kept | High | |
| TMR-003 | Cancel | Cancel on Tamara | "Payment cancelled"; cancelled; cart kept | High | |
| TMR-004 | Webhook (QA) | Pay, close browser before return | Passes QA Basic Auth; order paid in admin | Medium | |
| TMR-005 | Product page widget | Open a tyre, change qty | Widget shows instalment amount, updates | Low | |
| TMR-006 | Cart widget | Select Tamara | Tamara widget under the method | Low | |

## 10. TotalPay (4)

| ID | Scenario | Steps / Data | Expected Result | Priority | Status |
|---|---|---|---|---|---|
| TTP-001 | Successful card | TotalPay success test card | "Payment successful" by card; status Processing; one email; cart emptied | High | |
| TTP-002 | Declined card | TotalPay decline test card | "Payment failed"; cancelled; cart kept | High | |
| TTP-003 | Cancel | Cancel / Back on TotalPay | "Payment cancelled"; cancelled; cart kept | High | |
| TTP-004 | Callback | Callback URL `/checkout/totalpay/notify` (with QA Basic Auth) set in TotalPay; pay, close browser | Order still becomes paid in admin | Medium | |

## 11. All Gateways (9)

| ID | Scenario | Steps / Data | Expected Result | Priority | Status |
|---|---|---|---|---|---|
| GEN-001 | Fake success link | /checkout/<gateway>/return/<number>/success on unpaid order | Stays pending (not paid) | High | |
| GEN-002 | Cancel from another browser | Cancel link in browser B | Nothing changes | High | |
| GEN-003 | Refresh success page | Refresh 3 times | Still ONE email, one paid entry | High | |
| GEN-004 | Back after paying | Back to gateway, then forward | No second charge; stays paid | Medium | |
| GEN-005 | Order again after cancel | Place again from cart | New order + new payment page; old stays cancelled | High | |
| GEN-006 | No email before payment | Leave gateway page unpaid | No confirmation email | High | |
| GEN-007 | Paid status | Pay with each gateway | Admin status Processing, note "<Gateway> payment ..." | High | |
| GEN-008 | Gateway reference | Open order in admin | "<Gateway> reference: <id>" matches the gateway dashboard | Medium | |
| GEN-009 | Test mode on QA | Check API Mode per gateway | Test everywhere; no real charges | High | |

---

## Summary

| Section | Cases | High | Medium | Low |
|---|---|---|---|---|
| Login | 26 | 9 | 11 | 6 |
| Registration | 20 | 10 | 6 | 4 |
| Cart | 15 | 9 | 4 | 2 |
| Checkout | 20 | 10 | 6 | 4 |
| Payment Methods | 5 | 3 | 2 | 0 |
| COD | 5 | 2 | 3 | 0 |
| Stripe | 7 | 4 | 3 | 0 |
| Tabby | 6 | 3 | 2 | 1 |
| Tamara | 6 | 3 | 1 | 2 |
| TotalPay | 4 | 3 | 1 | 0 |
| All Gateways | 9 | 7 | 2 | 0 |
| **Total** | **123** | **63** | **41** | **19** |
