# FreeRTOS: tasks, queues, mutexes, stack
<!-- category: Software; tags: freertos rtos task queue semaphore mutex stack watchdog esp-idf priority isr; summary: The core FreeRTOS primitives, choosing stack sizes and priorities, working with interrupts and the usual traps. -->

## Tasks
```c
void sensor_task(void *arg) {
    for (;;) {
        read_sensor();
        vTaskDelay(pdMS_TO_TICKS(100));   // give the CPU to other tasks
    }
}

xTaskCreate(sensor_task, "sensor", 4096, NULL, 5, NULL);
```
- Stack size in vanilla FreeRTOS is in **words** (×4 bytes), in ESP-IDF it is in **bytes**.
- A task function never returns: an endless loop or `vTaskDelete(NULL)` at the end.
- A larger number means a higher priority. Tasks with equal priority take turns.
- ESP-IDF: `xTaskCreatePinnedToCore(…, 1)` — put heavy logic on core 1, since Wi-Fi runs on core 0.

## Passing data
| Primitive | Use |
|---|---|
| Queue (`xQueueSend` / `xQueueReceive`) | pass data (by copy) between tasks or from an interrupt |
| Binary semaphore | a "something happened" signal |
| Mutex | protect a shared resource (UART, I2C, SPI); has priority inheritance |
| Event group | wait for several flags at once |
| Task notification | the fastest signal to one specific task |
| Stream / Message buffer | a byte stream from one writer to one reader |

## From interrupts
- Only functions ending in **FromISR**: `xQueueSendFromISR`, `xSemaphoreGiveFromISR`, `vTaskNotifyGiveFromISR`.
- Finish with `portYIELD_FROM_ISR(woken)` to switch to the woken task right away.
```c
void IRAM_ATTR gpio_isr(void *arg) {
    BaseType_t woken = pdFALSE;
    vTaskNotifyGiveFromISR(btn_task, &woken);
    portYIELD_FROM_ISR(woken);
}

void btn_task_fn(void *arg) {
    for (;;) {
        ulTaskNotifyTake(pdTRUE, portMAX_DELAY);   // sleeps until signalled
        handle_button();
    }
}
```
- Cortex-M: interrupts that call the FreeRTOS API must have a priority **numerically not lower** than `configMAX_SYSCALL_INTERRUPT_PRIORITY` (i.e. logically lower), otherwise you get an assert or random crashes.

## Diagnostics
```c
UBaseType_t left = uxTaskGetStackHighWaterMark(NULL);   // minimum free stack ever (bytes in ESP-IDF)
size_t heap = xPortGetFreeHeapSize();
```
- `configCHECK_FOR_STACK_OVERFLOW 2` + `vApplicationStackOverflowHook()` catches stack overflows.
- ESP-IDF: "**Task watchdog got triggered**" — a task doesn't yield for too long (a loop without `vTaskDelay`); "**stack overflow in task**" — increase the stack.

## Common traps
- `vTaskDelay(100)` is 100 **ticks**, not milliseconds (ESP-IDF's default tick is 10 ms → 1 s). Always use `pdMS_TO_TICKS()`.
- `printf` or `ESP_LOGI` in a task with a 1…2 KB stack — overflow.
- **Deadlock**: two tasks take two mutexes in a different order. Always take them in the same order.
- **Priority inversion**: protect resources with a mutex, not a binary semaphore.
- Long processing inside an interrupt — move it to a task, only signal from the ISR.
