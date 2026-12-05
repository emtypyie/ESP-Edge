#include "evlog.h"
#include "esp_heap_caps.h"

bool evlog_alloc(evlog_t *l, uint32_t cap, uint32_t elem)
{
    evlog_free(l);
    l->buf = heap_caps_malloc((size_t)cap * elem, MALLOC_CAP_SPIRAM);
    l->cap = l->buf ? cap : 0;
    l->elem = elem;
    l->n = 0;
    l->dropped = 0;
    return l->buf != NULL;
}

void evlog_free(evlog_t *l)
{
    if (l->buf) {
        heap_caps_free(l->buf);
    }
    l->buf = NULL;
    l->cap = 0;
    l->n = 0;
}

void evlog_reset(evlog_t *l)
{
    l->n = 0;
    l->dropped = 0;
}

void *evlog_slot(evlog_t *l)
{
    if (l->n >= l->cap) {
        l->dropped++;
        return NULL;
    }
    return l->buf + (size_t)l->n * l->elem;
}

void evlog_commit(evlog_t *l)
{
    l->n++;
}

const void *evlog_at(const evlog_t *l, uint32_t i)
{
    return l->buf + (size_t)i * l->elem;
}
