#include <cstdlib>
#include <cstdio>
#include <cstring>
#include <dlfcn.h>
#include <execinfo.h>
#include <fcntl.h>
#include <typeinfo>
#include <unistd.h>

extern "C" [[noreturn]] void __cxa_throw(void *p, std::type_info *type, void (*destroy)(void *)) {
    using Throw = void (*)(void *, std::type_info *, void (*)(void *));
    auto next = reinterpret_cast<Throw>(dlsym(RTLD_NEXT, "__cxa_throw"));
    if (type && std::strstr(type->name(), "out_of_range")) {
        char host[100]{}, path[160]{}, exe[120]{};
        gethostname(host, sizeof(host)-1);
        readlink("/proc/self/exe", exe, sizeof(exe)-1);
        snprintf(path, sizeof(path), "/probe/%s.log", host);
        int fd=open(path, O_WRONLY | O_CREAT | O_APPEND, 0666);
        if(fd == -1) fd=2;
        dprintf(fd,"throw %s from %s (slot %s)\n",type->name(),exe,getenv("num"));
        void* frames[32];
        int n=backtrace(frames,32);
        for(int i=1;i<n;i++) {
            Dl_info info{};
            if(dladdr(frames[i],&info)) {
                dprintf(fd,"%s +%#tx %s\n",info.dli_fname,static_cast<char*>(frames[i])-static_cast<char*>(info.dli_fbase), info.dli_sname ? info.dli_sname : "?");
            }
        }
        if(fd!=2)close(fd);
    }
    next(p,type,destroy);
    __builtin_unreachable();
}
