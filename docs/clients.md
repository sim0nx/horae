# Clients

The web interface shows these steps with your own addresses under **Connect devices** (in your profile).

Every application needs three things:

- the server: `https://horae.example.org` (if it wants a full address: `https://horae.example.org/dav/`)
- the user name: your e-mail address
- an [app password](access.md#app-passwords), created in the web interface, one per device

| Application | Steps |
|---|---|
| Android (DAVx⁵) | Add account, "Login with URL and user name", then choose what to synchronise |
| iPhone, iPad, Mac | Settings, Calendar accounts, add "Other": once as CalDAV, once as CardDAV account |
| Thunderbird | New calendar "On the network"; new address book "CardDAV". User name and server are enough |
| GNOME Evolution | New collection account, or new calendar/address book of type CalDAV/CardDAV |
| Others | The address of a single calendar is on its page under **Manage and share** |

## Programs and other services

Nothing can be read without an account, so there is no public address to subscribe to. For a program, a display in the
hall or another calendar service, create a [service account](access.md#accounts), share the calendar with it and give
it a key that can only read. The address of the calendar then answers with an `.ics` file:

```bash
curl -u display:<key> https://horae.example.org/dav/calendars/anna/default/
```

## If it does not work

- **Password refused:** the account password does not work in applications unless the administrator allowed it. Create an
  app password.
- **Nothing found:** give the full address ending in `/dav/`. The server does not guess outside its root.
- **A shared calendar is missing:** switch on "On my devices" for it under **Manage and share**.
