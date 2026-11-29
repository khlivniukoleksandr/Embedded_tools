# FreeRTOS: задачі, черги, м'ютекси, стек
<!-- category: Програмне; tags: freertos rtos task задача queue черга semaphore mutex stack стек watchdog esp-idf priority isr; summary: Основні примітиви FreeRTOS, як вибрати розмір стека й пріоритети, робота з перериваннями й типові пастки. -->

## Задачі
```c
void sensor_task(void *arg) {
    for (;;) {
        read_sensor();
        vTaskDelay(pdMS_TO_TICKS(100));   // віддати процесор іншим задачам
    }
}

xTaskCreate(sensor_task, "sensor", 4096, NULL, 5, NULL);
```
- Розмір стека у ванільному FreeRTOS — у **словах** (×4 байти), в ESP-IDF — у **байтах**.
- Функція задачі ніколи не повертається: нескінченний цикл або `vTaskDelete(NULL)` наприкінці.
- Більше число — вищий пріоритет. Задачі з однаковим пріоритетом ділять процесор по черзі.
- ESP-IDF: `xTaskCreatePinnedToCore(…, 1)` — важку логіку на ядро 1, бо Wi-Fi працює на ядрі 0.

## Обмін даними
| Примітив | Для чого |
|---|---|
| Черга (`xQueueSend` / `xQueueReceive`) | передати дані (копією) між задачами або з переривання |
| Бінарний семафор | сигнал «подія сталася» |
| М'ютекс | захист спільного ресурсу (UART, I2C, SPI); з успадкуванням пріоритету |
| Event group | очікування кількох прапорців одночасно |
| Task notification | найшвидший сигнал одній конкретній задачі |
| Stream / Message buffer | потік байтів від одного писача до одного читача |

## З переривань
- Лише функції з суфіксом **FromISR**: `xQueueSendFromISR`, `xSemaphoreGiveFromISR`, `vTaskNotifyGiveFromISR`.
- Наприкінці — `portYIELD_FROM_ISR(woken)`, щоб одразу перемкнутися на розбуджену задачу.
```c
void IRAM_ATTR gpio_isr(void *arg) {
    BaseType_t woken = pdFALSE;
    vTaskNotifyGiveFromISR(btn_task, &woken);
    portYIELD_FROM_ISR(woken);
}

void btn_task_fn(void *arg) {
    for (;;) {
        ulTaskNotifyTake(pdTRUE, portMAX_DELAY);   // спить, доки не прийде сигнал
        handle_button();
    }
}
```
- Cortex-M: переривання, що викликають API FreeRTOS, мають пріоритет **числово не менший** за `configMAX_SYSCALL_INTERRUPT_PRIORITY` (тобто логічно нижчий), інакше — assert або випадкові збої.

## Діагностика
```c
UBaseType_t left = uxTaskGetStackHighWaterMark(NULL);   // мінімум вільного стека (ESP-IDF — у байтах)
size_t heap = xPortGetFreeHeapSize();
```
- `configCHECK_FOR_STACK_OVERFLOW 2` + `vApplicationStackOverflowHook()` — ловить переповнення стека.
- ESP-IDF: «**Task watchdog got triggered**» — задача довго не віддає процесор (цикл без `vTaskDelay`); «**stack overflow in task**» — збільште стек.

## Типові пастки
- `vTaskDelay(100)` — це 100 **тіків**, а не мілісекунд (в ESP-IDF тік за замовчуванням 10 мс → 1 с). Завжди `pdMS_TO_TICKS()`.
- `printf` чи `ESP_LOGI` у задачі зі стеком 1…2 КБ — переповнення.
- **Взаємне блокування**: дві задачі беруть два м'ютекси в різному порядку. Беріть завжди в однаковому.
- **Інверсія пріоритетів**: для захисту ресурсу — м'ютекс, а не бінарний семафор.
- Довга обробка в перериванні — переносьте в задачу, у перериванні лише сигнал.
