#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"

#include "node_https.h"

static SemaphoreHandle_t s_https_lock;

void node_https_lock(void)
{
    if (!s_https_lock) {
        s_https_lock = xSemaphoreCreateMutex();
    }
    if (s_https_lock) {
        xSemaphoreTake(s_https_lock, portMAX_DELAY);
    }
}

void node_https_unlock(void)
{
    if (s_https_lock) {
        xSemaphoreGive(s_https_lock);
    }
}
