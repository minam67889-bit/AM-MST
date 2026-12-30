# Residential VPN Android 1.0.13 — تحلیل معماری و ارجاع کد

## دامنه و اعتبار شواهد

- APK بررسی‌شده: `1.0.13`، `versionCode 13`، SHA-256: `ae948f0c63f7da6f9759a154dce63d08dfcd38083ef1563991c9b560536aae8d`.
- بله؛ شواهد قبلی از **GitHub Actions** به دست آمد. Workflow APK را دریافت و hash آن را با manifest تطبیق داد، با `apktool` decode کرد و روی APK، از جمله فایل‌های native، `strings` اجرا کرد. JADX نیز اجرا شد، اما خروجی JADX با خطاهای محدود کامل نبود.
- این روند به معنی بازیابی سورس اصلی Dart یا decompile موفق `libapp.so` و `libsdk_ffi.so` نیست. `libapp.so` کد Flutter/Dart AOT است؛ گزارش موجود فقط رشته‌های قابل‌مشاهده و فایل حاوی آن‌ها را ثبت می‌کند. سورس decompiled یا خود فایل‌های `.so` در خروجی ذخیره‌شده/checkout فعلی نیستند.
- همهٔ مسیرهای زیر که از فایل‌های APK آمده‌اند **کاندید بر اساس رشتهٔ ایستا** هستند، نه اثبات درخواست زنده. فایل‌های کد decodeشده در این آرشیو زیر `decompiled/` قرار دارند؛ گزارش‌های استاتیک تکمیلی در مخزن پروژه زیر `analysis-residential/report/` هستند.

## فایل‌های اپ و یافته‌های مربوط

بر اساس انتساب فایل در `static-triage.json`، فایل‌های native زیر شامل رشته‌های مرتبط هستند:

- `lib/arm64-v8a/libapp.so`، `lib/armeabi-v7a/libapp.so`، `lib/x86_64/libapp.so`: شامل دامنه‌های `residentialvpn.io`، `shifter.io`، `thrum.residentialvpn.io`، `residential-vpn.b-cdn.net` و رشتهٔ مسیر `/proxy.json`.
- `lib/arm64-v8a/libsdk_ffi.so`، `lib/armeabi-v7a/libsdk_ffi.so`، `lib/x86_64/libsdk_ffi.so`: شامل candidate pathهایی از خانوادهٔ `/v1/...`؛ بسته به ABI، از جمله `/v1/terms`، `/v1/connectwss/v1/terms`، `/v1/connect/v1/termsanswered` و `/v1/connM3`.
- دادهٔ کشورها در Flutter asset مربوطه استخراج و در [countries.json](../report/countries.json) ثبت شده است: ۱۲۰ کشور با tier/region. این فهرست، IP یا میزبان اختصاصی هر کشور را مشخص نمی‌کند.

لینک‌های کامل میزبان/منابعی که واقعاً در رشته‌ها دیده شده‌اند:

- https://residentialvpn.io/sdk
- https://residentialvpn.io/terms
- https://residentialvpn.io/privacy-policy
- https://residential-vpn.b-cdn.net/version.json
- `shifter.io` و `thrum.residentialvpn.io` نیز در فایل‌های native دیده شده‌اند، اما گزارش به‌تنهایی scheme، host نهایی API، یا پایه‌مسیر دقیق درخواست را برایشان ثابت نمی‌کند.

## APIهای کاندید APK — میزبان نهایی نامشخص

رشته‌های مسیرِ مرتبطِ ثبت‌شده در فایل‌های native عبارت‌اند از:

- `/proxy.json` — `libapp.so`
- `/v1/terms` — `libsdk_ffi.so`
- `/v1/connectwss/v1/terms` — `libsdk_ffi.so` در برخی ABIها
- `/v1/connect/v1/termsanswered` — `libsdk_ffi.so` در برخی ABIها
- `/v1/connM3` و رشتهٔ ناقص `/connectM3{` — `libsdk_ffi.so` در گزارش ABI مربوطه

**URL کامل API برای این مسیرها از خروجی موجود قابل‌تعیین نیست**؛ ساختن URL با چسباندن این pathها به یکی از دامنه‌های مشاهده‌شده حدس‌زدن خواهد بود. پارامترها، HTTP method، body، WebSocket بودن، فراخوانی واقعی و پاسخ سرور نیز در static triage اثبات نشده‌اند.

## مرجع عمومی Shifter — مستقل از اثبات APK

فایل asset کشورها به مخزن عمومی `shifter-io/web-proxy` و commit زیر نسبت دارد. کد این مخزن معماری مشابهی نشان می‌دهد، ولی به‌تنهایی ثابت نمی‌کند اپ Android همین APIها یا همین transport را فراخوانی می‌کند:

- [src/sdk_api.rs — routeها و پاسخ config/ticket](https://github.com/shifter-io/web-proxy/blob/4e618b8e458035fff6d39aa2bfbda3300e47d329/src/sdk_api.rs#L176-L195)
- [web/sdk/src/client.js — جریان درخواست‌های کلاینت](https://github.com/shifter-io/web-proxy/blob/4e618b8e458035fff6d39aa2bfbda3300e47d329/web/sdk/src/client.js#L41-L85)
- [src/config.rs — میزبان بالادستی و ساخت routing username](https://github.com/shifter-io/web-proxy/blob/4e618b8e458035fff6d39aa2bfbda3300e47d329/src/config.rs#L350-L405) و [username](https://github.com/shifter-io/web-proxy/blob/4e618b8e458035fff6d39aa2bfbda3300e47d329/src/config.rs#L447-L465)
- [src/relay/socks.rs — پیاده‌سازی SOCKS5 در gateway](https://github.com/shifter-io/web-proxy/blob/4e618b8e458035fff6d39aa2bfbda3300e47d329/src/relay/socks.rs#L20-L82)

APIهای کاملِ **مرجع عمومی** (نه endpointهای تأییدشدهٔ APK):

- `GET https://{control-origin}/api/v1/config`
- `POST https://{control-origin}/api/v1/sessions`
- `GET https://{control-origin}/api/v1/session/tickets`
- `GET https://{control-origin}/api/v1/session`
- `DELETE https://{control-origin}/api/v1/session`
- `POST https://{control-origin}/api/v1/session/reconnect`
- `POST https://{control-origin}/api/v1/session/recover`
- `POST https://{control-origin}/api/v1/session/country`
- ticket پاسخ runtime origin جداگانه می‌دهد؛ این مرجع، endpointهای بالا را با دامنهٔ production ثابت hard-code نمی‌کند. بنابراین `{control-origin}` را نمی‌توان از این سورس به یک host واقعی اپ تبدیل کرد.

## معماری اتصالِ قابل استناد

در کد عمومی مرجع، client با control API نشست و ticket می‌گیرد؛ runtime جداست؛ سپس gateway برای ترافیک خروجی از SOCKS5 با username/password به upstream متصل می‌شود. Host upstream از الگوی `{region}.p.shifter.io` ساخته می‌شود و پورت تنظیم پیش‌فرض production در این کد `443` است. credential در secret سمت gateway خوانده می‌شود.

این فقط معماری کد عمومی Shifter است. از APK فعلی **IPهای واقعی سرورها، credential، host دقیق API، این‌که خود اپ Android مستقیماً SOCKS5 می‌زند، یا قالب کامل کانفیگ** به دست نیامده است.

## چرخش IP

در یافته‌های ایستا، شاهدی برای loop یا سیاست تغییر IP چندباره در دقیقه پیدا نشده است. دادهٔ فعلی نه تغییر خروجی IP را زمان‌سنجی می‌کند و نه رویدادهای reconnect را ثبت می‌کند؛ بنابراین نمی‌توان چرخش احتمالی pool بالادستی را از reconnect کلاینت تفکیک کرد.
