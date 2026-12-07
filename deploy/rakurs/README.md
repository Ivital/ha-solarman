# RAKURS — інфраструктура

Основний код: [standalone](standalone/). [Операційні сценарії та маніфест](standalone/ops/) визначають перевірений склад розгортання. MySQL-схеми та каталоги сигналів тут залишаються джерелом для RAKURS. Довідковий профіль Modbus: [reference](reference/). HTTP ACME/redirect шаблон та TLS-діагностика застосовуються лише до домену RAKURS. Робочий HTTPS-шаблон: [nginx-standalone-static.conf](standalone/nginx-standalone-static.conf).

Встановлення, зміна конфігурацій та міграції БД — окремі контрольовані процедури, не автоматична дія при оновленні Git.
