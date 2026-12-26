# Bin-test
Testing

زیرساخت مسابقات باینری فوتبال شبیه‌سازی دوبعدی RoboCup، برای ثبت و مقایسهٔ نتایج مستقل از مخزن توسعهٔ تیم.

- [راهنمای فارسی اجرای مسابقه و افزودن تیم](docs/USAGE_FA.md)
- [فهرست شناسه‌ها و بسته‌های مجاز](teams/catalog.json)
- [باینری ۹ تیم برتر روبوکاپ ۲۰۲۶](https://github.com/SepehrNrcss2d/Bin-test/releases/tag/robocup2026-top9-binaries)
- [فرم پیشرفته و حالت دوره‌ای](https://github.com/SepehrNrcss2d/Bin-test/actions/workflows/matches-advanced.yml)
- [فرم اجرای دستی در GitHub Actions](https://github.com/SepehrNrcss2d/Bin-test/actions/workflows/matches.yml)

فرم فارسی یک تیم اصلی و حداکثر سه حریف می‌گیرد. تعداد پیش‌فرض پنج بازی مقابل هر حریف است. سرور ثابت ۱۹٫۰٫۰ ابتدا دو نیمهٔ عادی را برگزار می‌کند. وقت اضافه و پنالتی تعیین برنده دو گزینهٔ مستقل‌اند. فرم ساده پیش‌فرض مسابقات را اجرا می‌کند و پیش‌نمایش گزینه‌ای جداست. خلاصهٔ فارسی نتایج هر حریف، امتیاز هر دوره و شیوهٔ تعیین برنده در صفحهٔ اجرا نمایش داده می‌شود.

بسته‌های رسمی برای ارزیابی غیرتجاری طبق CC BY-NC 4.0 و با ذکر منبع در دسترس‌اند. [مجموعهٔ رسمی لیگ](https://github.com/rcsoccersim/RoboCup2026) · [مجوز مجموعه](https://creativecommons.org/licenses/by-nc/4.0/)

آزمون‌های زیرساخت با داده و پردازش‌های ساختگی اجرا می‌شوند.

~~~bash
python3 -m unittest discover -s tests -v
~~~
