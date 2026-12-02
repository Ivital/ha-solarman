# V66: TLS та sandbox

Після успішного приймання V65.1 та резервного відновлення запустити
`bash deploy/rakurs/standalone/deploy_v66_security.sh --check`, потім
`bash deploy/rakurs/standalone/deploy_v66_security.sh --apply --git-ref FULL_SHA`.
Сценарій призначений для поточного некомісованого розгортання RAKURS.
Він не змінює SQL-акаунти, не запускає опитування і не змінює код застосунку.
Потрібний короткий перезапуск вебсервісу. У разі помилки видаляються лише
створені цим запуском drop-in та CA, відновлюється робота таймера і вебсервісу.
Суворий TLS застосовується до web та alert; server-side REQUIRE SSL для
rakurs_web не змінюється, щоб не зламати чинні адміністративні сценарії.
Агенту дозволено тільки IP MySQL. Під час фізичного приймання додати
окремий погоджений IPAddressAllow=/32 та RAKURS_ALLOWED_GATEWAY_IPS,
не вимикати IPAddressDeny=any. IP-фільтр не обмежує порт на дозволеній IP.
Перевірка systemd-run не запускає poll_worker і не є прийманням реальних
інверторів. Вона перевіряє TLS, capabilities, seccomp та заборону loopback.

V66.1: дозволено точний старий фрагмент web без двох рядків CacheDirectory,
лише якщо 59-weather-cache.conf має точний погоджений вміст і systemd
підтверджує ефективні CacheDirectory=rakurs-weather та режим 0750.
Інші розбіжності зупиняють деплой; базові unit-файли не перезаписуються.
