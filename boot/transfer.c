/* Intended for a private initramfs only. TEST_FILE builds cannot open disks. */
#define _GNU_SOURCE
#include <fcntl.h>
#include <inttypes.h>
#include <linux/fs.h>
#include <sha2.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <unistd.h>

typedef uint64_t U;
#define NUM "%" SCNu64
#define MAX_IO (4u*1024u*1024u)
#define LIMIT 250000
static unsigned char buffer[MAX_IO];
static int changed;
#define CHECK(cond) do { if (!(cond)) { \
    fprintf(stderr,"Failed safety or I/O check at line %d (%s).\n", __LINE__, #cond);\
    exit(changed ? 2 : 1); } } while (0)
struct chunk { U pos[3], len; unsigned char digest[32]; };
struct interval { U start, end; int scratch; };
enum { SOURCE, DEST, STAGE };
static int by_offset(const void *aa,const void *bb) {
    const struct interval *a=aa,*b=bb;
    return (a->start>b->start)-(a->start<b->start);
}
static void read_checked(int fd, const struct chunk *c, int which) {
    unsigned char hash[SHA256_DIGEST_LENGTH];
    CHECK(pread(fd,buffer,c->len,c->pos[which])==(ssize_t)c->len);
    SHA2_CTX ctx;
    SHA256Init(&ctx);
    SHA256Update(&ctx,buffer,c->len);
    SHA256Final(hash,&ctx);
    CHECK(!memcmp(c->digest,hash,sizeof hash));
}
static void zero_gap(int fd,U from,U to) {
    CHECK(from<=to);
    if(from==to) return;
#ifndef TEST_FILE
    /* BLKDISCARD alone does not promise that reads return zeroes. */
    U range[2]={from,to-from};
    if(ioctl(fd,BLKZEROOUT,range)==0) return;
#endif
    memset(buffer,0,to-from>MAX_IO ? MAX_IO : to-from);
    while(from<to){
        U len=to-from>MAX_IO ? MAX_IO : to-from;
        CHECK(pwrite(fd,buffer,len,from)==(ssize_t)len);
        from+=len;
    }
}
static void validate(struct chunk *v, U n, U bytes, U root, U rootlen) {
    struct interval *parts=calloc(n*3,sizeof *parts);
    CHECK(parts!=NULL);
    U prev=0;
    for(U i=0;i<n;i++){
        U len=v[i].len;
        CHECK(len>0 && len<=MAX_IO && len%512==0 && len<=bytes);
        for(int j=0;j<3;j++){
            U p=v[i].pos[j];
            CHECK(p%512==0 && p<=bytes-len);
            parts[i*3+j]=(struct interval){p,p+len,j==STAGE};
        }
        CHECK(v[i].pos[SOURCE]>=root && v[i].pos[SOURCE]+len<=root+rootlen);
        CHECK(v[i].pos[DEST]>=prev);
        prev=v[i].pos[DEST]+len;
    }
    CHECK(v[0].pos[DEST]==0);
    qsort(parts,3*n,sizeof *parts,by_offset);
    U used=0,staged=0;
    for(U i=0;i<n*3;i++){
        struct interval p=parts[i];
        CHECK(p.start>=staged);
        if(p.scratch){
            CHECK(p.start>=used);
            staged=p.end;
        }else if(p.end>used) used=p.end;
    }
    free(parts);
}
int main(int argc,char **argv) {
    setvbuf(stdout,NULL,_IONBF,0);
    CHECK(argc==3);
    FILE *plan=fopen(argv[1],"r");
    CHECK(plan!=NULL);
    U size,root,rootlen,n;
    CHECK(fscanf(plan,"VPS2W1 " NUM " " NUM " " NUM " " NUM,&size,&root,&rootlen,&n)==4);
    CHECK(size>=4096 && size<=INT64_MAX && root<size && rootlen<=size-root);
    CHECK(n>0 && n<=LIMIT);
    struct chunk *v=calloc(n,sizeof *v);
    CHECK(v!=NULL);
    for(U i=0;i<n;i++){
        struct chunk *c=v+i;
        CHECK(fscanf(plan," " NUM " " NUM " " NUM " " NUM,c->pos,c->pos+1,c->pos+2,&c->len)==4);
        for(int k=0;k<32;k++) CHECK(fscanf(plan,"%2hhx",&c->digest[k])==1);
    }
    char extra;
    CHECK(fscanf(plan," %c",&extra)==EOF && !ferror(plan));
    fclose(plan);
    validate(v,n,size,root,rootlen);
    struct stat st;
    CHECK(!lstat(argv[2],&st));
#ifdef TEST_FILE
    CHECK(S_ISREG(st.st_mode) && (U)st.st_size==size);
    int fd=open(argv[2],O_RDWR|O_NOFOLLOW);
    CHECK(fd>=0 && !fstat(fd,&st) && S_ISREG(st.st_mode));
#else
    CHECK(getppid()==1 && getuid()==0 && access("/verified-vps2w",F_OK)==0);
    CHECK(S_ISBLK(st.st_mode) && size>=48ULL*1024*1024*1024);
    int fd=open(argv[2],O_RDWR|O_EXCL|O_NOFOLLOW);
    U capacity=0;
    int sector=0;
    CHECK(fd>=0 && !ioctl(fd,BLKGETSIZE64,&capacity) && capacity==size);
    CHECK(!ioctl(fd,BLKSSZGET,&sector) && sector==512);
#endif
    puts("1/5 Checking every source range before writing");
    for(U i=0;i<n;i++) {
        read_checked(fd,v+i,SOURCE);
        if(!i) CHECK(buffer[510]==0x55 && buffer[511]==0xaa);
    }
    puts("2/5 Staging outside source and destination");
    changed=1;
    for(U i=0;i<n;i++){
        read_checked(fd,v+i,SOURCE);
        CHECK(pwrite(fd,buffer,v[i].len,v[i].pos[STAGE])==(ssize_t)v[i].len);
    }
    CHECK(!fsync(fd));
#ifndef TEST_FILE
    CHECK(!ioctl(fd,BLKFLSBUF,0));
#endif
    puts("3/5 Checking staged data");
    for(U i=0;i<n;i++) read_checked(fd,v+i,STAGE);
    puts("4/5 Copying system data");
    for(U i=0;i<n;i++){
        read_checked(fd,v+i,STAGE);
        CHECK(pwrite(fd,buffer,v[i].len,v[i].pos[DEST])==(ssize_t)v[i].len);
    }
    CHECK(!fsync(fd));
#ifndef TEST_FILE
    CHECK(!ioctl(fd,BLKFLSBUF,0));
#endif
    puts("5/5 Reading back the installation and zeroing unused space");
    for(U i=0;i<n;i++) read_checked(fd,v+i,DEST);
    U pos=0;
    for(U i=0;i<n;i++){
        zero_gap(fd,pos,v[i].pos[DEST]);
        pos=v[i].pos[DEST]+v[i].len;
    }
    zero_gap(fd,pos,size);
    CHECK(!fsync(fd) && !close(fd));
    free(v);
    puts("Image verified.");
    return 0;
}
