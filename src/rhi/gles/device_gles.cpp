// GLES 3.0 backend of the RHI.
#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <GLES3/gl3.h>
#include <GLES2/gl2ext.h>

#include <cstdio>
#include <cstring>
#include <unordered_map>
#include <vector>

#include "core/log.hpp"
#include "rhi/rhi.hpp"

namespace alia::rhi {
namespace {

struct GlBuffer {
    GLuint id;
    GLenum target;
};
struct GlTexture {
    GLuint id;
    int width, height;
    Format format;
    EGLImageKHR image = EGL_NO_IMAGE_KHR;  // an imported dmabuf
    Wrap wrap = Wrap::Clamp;
    bool mipmaps = false;
};

// The number of mip levels down to 1x1.
int mip_levels(int w, int h) {
    int n = 1;
    for (int s = std::max(w, h); s > 1; s >>= 1) n++;
    return n;
}

// Data textures (rhi.hpp): internal format, format, type.
struct DataFormat {
    GLenum internal, format, type;
    size_t texel;
};
DataFormat data_format(Format f) {
    switch (f) {
    case Format::R8: return {GL_R8, GL_RED, GL_UNSIGNED_BYTE, 1};
    case Format::R16F: return {GL_R16F, GL_RED, GL_FLOAT, 4};
    case Format::RGBA16F: return {GL_RGBA16F, GL_RGBA, GL_FLOAT, 16};
    default: return {0, 0, 0, 0};
    }
}
struct GlTarget {
    GLuint fbo;
    int width, height;
    bool has_depth;
};
struct GlPipeline {
    GLuint program;
    PipelineDesc desc;
};

GLuint compile(GLenum type, const char* src, std::string* error) {
    GLuint s = glCreateShader(type);
    glShaderSource(s, 1, &src, nullptr);
    glCompileShader(s);
    GLint ok = 0;
    glGetShaderiv(s, GL_COMPILE_STATUS, &ok);
    if (!ok) {
        char log[2048];
        glGetShaderInfoLog(s, sizeof log, nullptr, log);
        *error = std::string(type == GL_VERTEX_SHADER ? "vertex" : "fragment") + " shader: " + log;
        glDeleteShader(s);
        return 0;
    }
    return s;
}

class GlesDevice final : public Device {
public:
    GlesDevice() {
        glGenBuffers(1, &ubo_);
        glBindBuffer(GL_UNIFORM_BUFFER, ubo_);
        glBufferData(GL_UNIFORM_BUFFER, kUboSize, nullptr, GL_DYNAMIC_DRAW);
        glGenVertexArrays(1, &vao_);
        glBindVertexArray(vao_);
        glGenSamplers(kSamplers, samplers_);
        for (int i = 0; i < kSamplers; i++) {  // [filter + 2 * wrap + 4 * mipmaps]
            const bool linear = i & 1, mips = i & 4;
            GLint f = linear ? GL_LINEAR : GL_NEAREST, w = i & 2 ? GL_REPEAT : GL_CLAMP_TO_EDGE;
            // with mipmaps: nearest texels (or linear), blended between the two nearest levels
            GLint min = mips ? (linear ? GL_LINEAR_MIPMAP_LINEAR : GL_NEAREST_MIPMAP_LINEAR) : f;
            glSamplerParameteri(samplers_[i], GL_TEXTURE_MIN_FILTER, min);
            glSamplerParameteri(samplers_[i], GL_TEXTURE_MAG_FILTER, f);
            glSamplerParameteri(samplers_[i], GL_TEXTURE_WRAP_S, w);
            glSamplerParameteri(samplers_[i], GL_TEXTURE_WRAP_T, w);
        }
    }

    ~GlesDevice() override {
        for (auto& [k, b] : buffers_) glDeleteBuffers(1, &b.id);
        for (auto& [k, t] : textures_) {
            glDeleteTextures(1, &t.id);
            destroy_image(t.image);
        }
        for (auto& [k, f] : fences_) glDeleteSync(f);
        for (auto& [k, t] : targets_) glDeleteFramebuffers(1, &t.fbo);
        for (auto& [k, p] : pipelines_) glDeleteProgram(p.program);
        glDeleteBuffers(1, &ubo_);
        glDeleteVertexArrays(1, &vao_);
        glDeleteSamplers(kSamplers, samplers_);
    }

    BufferH create_buffer(const BufferDesc& d) override {
        GlBuffer b{0, d.usage == BufferUsage::Index16 ? GLenum(GL_ELEMENT_ARRAY_BUFFER) : GLenum(GL_ARRAY_BUFFER)};
        glGenBuffers(1, &b.id);
        bind_buffer(b.target, b.id);
        glBufferData(b.target, GLsizeiptr(d.size), d.data, d.dynamic ? GL_DYNAMIC_DRAW : GL_STATIC_DRAW);
        BufferH h{next_++};
        buffers_[h.id] = b;
        return h;
    }

    void update_buffer(BufferH h, const void* data, size_t size, size_t offset) override {
        auto& b = buffers_.at(h.id);
        bind_buffer(b.target, b.id);
        glBufferSubData(b.target, GLintptr(offset), GLsizeiptr(size), data);
    }

    TextureH create_texture(const TextureDesc& d) override {
        GlTexture t{0, d.width, d.height, d.format};
        t.wrap = d.wrap;
        const bool etc2 = d.format == Format::Etc2Rgb || d.format == Format::Etc2Rgba;
        t.mipmaps = etc2 ? d.levels && d.levels->size() > 1 : d.mipmaps && d.format == Format::RGBA8;
        const int levels = etc2 ? (d.levels ? int(d.levels->size()) : 1) : t.mipmaps ? mip_levels(d.width, d.height) : 1;
        glGenTextures(1, &t.id);
        forget_textures();
        glBindTexture(GL_TEXTURE_2D, t.id);
        GLint filter = d.filter == Filter::Linear ? GL_LINEAR : GL_NEAREST;
        GLint min_filter = !t.mipmaps ? filter : d.filter == Filter::Linear ? GL_LINEAR_MIPMAP_LINEAR : GL_NEAREST_MIPMAP_LINEAR;
        GLint wrap = d.wrap == Wrap::Repeat ? GL_REPEAT : GL_CLAMP_TO_EDGE;
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, min_filter);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, filter);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, wrap);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, wrap);
        switch (d.format) {
        case Format::RGBA8:
            if (d.pixels) {
                // GL's first row is the bottom one; flip so the API stays top-row-first.
                std::vector<uint8_t> flipped(size_t(d.width) * d.height * 4);
                const auto* src = static_cast<const uint8_t*>(d.pixels);
                size_t row = size_t(d.width) * 4;
                for (int y = 0; y < d.height; y++)
                    std::memcpy(&flipped[(d.height - 1 - y) * row], src + y * row, row);
                glTexStorage2D(GL_TEXTURE_2D, levels, GL_RGBA8, d.width, d.height);
                glPixelStorei(GL_UNPACK_ALIGNMENT, 1);
                glTexSubImage2D(GL_TEXTURE_2D, 0, 0, 0, d.width, d.height, GL_RGBA, GL_UNSIGNED_BYTE, flipped.data());
                if (t.mipmaps) glGenerateMipmap(GL_TEXTURE_2D);
            } else {
                glTexStorage2D(GL_TEXTURE_2D, levels, GL_RGBA8, d.width, d.height);
            }
            break;
        case Format::Etc2Rgb:
        case Format::Etc2Rgba: {
            const GLenum internal = d.format == Format::Etc2Rgba ? GL_COMPRESSED_RGBA8_ETC2_EAC : GL_COMPRESSED_RGB8_ETC2;
            glTexStorage2D(GL_TEXTURE_2D, levels, internal, d.width, d.height);
            for (int i = 0; d.levels && i < levels; i++) {
                const auto& l = (*d.levels)[size_t(i)];
                glCompressedTexSubImage2D(GL_TEXTURE_2D, i, 0, 0, std::max(1, d.width >> i), std::max(1, d.height >> i),
                                          internal, GLsizei(l.size()), l.data());
            }
            break;
        }
        case Format::Depth24:
            glTexStorage2D(GL_TEXTURE_2D, 1, GL_DEPTH_COMPONENT24, d.width, d.height);
            break;
        case Format::Depth32F:
            glTexStorage2D(GL_TEXTURE_2D, 1, GL_DEPTH_COMPONENT32F, d.width, d.height);
            break;
        case Format::R8:
        case Format::R16F:
        case Format::RGBA16F: {
            const DataFormat f = data_format(d.format);
            glTexStorage2D(GL_TEXTURE_2D, 1, f.internal, d.width, d.height);
            if (d.pixels) {
                glPixelStorei(GL_UNPACK_ALIGNMENT, 1);
                glTexSubImage2D(GL_TEXTURE_2D, 0, 0, 0, d.width, d.height, f.format, f.type, d.pixels);
            }
            break;
        }
        }
        TextureH h{next_++};
        textures_[h.id] = t;
        return h;
    }

    void update_texture(TextureH h, const void* pixels) override {
        const auto& t = textures_.at(h.id);
        if (t.format != Format::RGBA8) return;
        std::vector<uint8_t> flipped(size_t(t.width) * t.height * 4);
        const auto* src = static_cast<const uint8_t*>(pixels);
        size_t row = size_t(t.width) * 4;
        for (int y = 0; y < t.height; y++) std::memcpy(&flipped[(t.height - 1 - y) * row], src + y * row, row);
        forget_textures();
        glBindTexture(GL_TEXTURE_2D, t.id);
        glPixelStorei(GL_UNPACK_ALIGNMENT, 1);
        glTexSubImage2D(GL_TEXTURE_2D, 0, 0, 0, t.width, t.height, GL_RGBA, GL_UNSIGNED_BYTE, flipped.data());
        if (t.mipmaps) glGenerateMipmap(GL_TEXTURE_2D);
    }

    void update_texture_rect(TextureH h, int x, int y, int w, int hgt, const void* pixels) override {
        const auto& t = textures_.at(h.id);
        if (t.format != Format::RGBA8 || x < 0 || y < 0 || w <= 0 || hgt <= 0 || x + w > t.width || y + hgt > t.height) return;
        // GL's first row is the bottom one: the rect's rows reversed, placed from the bottom.
        std::vector<uint8_t> flipped(size_t(w) * hgt * 4);
        const auto* src = static_cast<const uint8_t*>(pixels);
        const size_t row = size_t(w) * 4;
        for (int r = 0; r < hgt; r++) std::memcpy(&flipped[(hgt - 1 - r) * row], src + r * row, row);
        forget_textures();
        glBindTexture(GL_TEXTURE_2D, t.id);
        glPixelStorei(GL_UNPACK_ALIGNMENT, 1);
        glTexSubImage2D(GL_TEXTURE_2D, 0, x, t.height - y - hgt, w, hgt, GL_RGBA, GL_UNSIGNED_BYTE, flipped.data());
        if (t.mipmaps) glGenerateMipmap(GL_TEXTURE_2D);
    }

    void update_data_texture(TextureH h, const void* data, size_t row_bytes) override {
        const auto& t = textures_.at(h.id);
        const DataFormat f = data_format(t.format);
        if (!f.internal || t.image != EGL_NO_IMAGE_KHR) return;
        forget_textures();
        glBindTexture(GL_TEXTURE_2D, t.id);
        glPixelStorei(GL_UNPACK_ALIGNMENT, 1);
        glPixelStorei(GL_UNPACK_ROW_LENGTH, row_bytes ? GLint(row_bytes / f.texel) : 0);
        glTexSubImage2D(GL_TEXTURE_2D, 0, 0, 0, t.width, t.height, f.format, f.type, data);
        glPixelStorei(GL_UNPACK_ROW_LENGTH, 0);
    }

    TextureH import_dmabuf(const DmabufDesc& d, std::string* error) override {
        EGLDisplay dpy = eglGetCurrentDisplay();
        auto create = reinterpret_cast<PFNEGLCREATEIMAGEKHRPROC>(eglGetProcAddress("eglCreateImageKHR"));
        auto target = reinterpret_cast<PFNGLEGLIMAGETARGETTEXTURE2DOESPROC>(eglGetProcAddress("glEGLImageTargetTexture2DOES"));
        const char* ext = dpy != EGL_NO_DISPLAY ? eglQueryString(dpy, EGL_EXTENSIONS) : nullptr;
        if (!create || !target || !ext || !std::strstr(ext, "EGL_EXT_image_dma_buf_import")) {
            *error = "no EGL_EXT_image_dma_buf_import";
            return {};
        }
        const bool modifiers = std::strstr(ext, "EGL_EXT_image_dma_buf_import_modifiers") != nullptr;
        constexpr EGLint kR8 = 0x20203852;  // DRM_FORMAT_R8: fourcc 'R', '8', ' ', ' '
        EGLint attrs[] = {EGL_WIDTH, d.width, EGL_HEIGHT, d.height, EGL_LINUX_DRM_FOURCC_EXT, kR8,
                          EGL_DMA_BUF_PLANE0_FD_EXT, d.fd, EGL_DMA_BUF_PLANE0_OFFSET_EXT, EGLint(d.offset),
                          EGL_DMA_BUF_PLANE0_PITCH_EXT, EGLint(d.stride),
                          EGL_DMA_BUF_PLANE0_MODIFIER_LO_EXT, EGLint(uint32_t(d.modifier)),
                          EGL_DMA_BUF_PLANE0_MODIFIER_HI_EXT, EGLint(uint32_t(d.modifier >> 32)), EGL_NONE};
        if (!modifiers) attrs[14] = EGL_NONE;  // linear only: leave the modifier out
        EGLImageKHR image = create(dpy, EGL_NO_CONTEXT, EGL_LINUX_DMA_BUF_EXT, nullptr, attrs);
        if (image == EGL_NO_IMAGE_KHR) {
            char buf[64];
            std::snprintf(buf, sizeof buf, "eglCreateImageKHR: 0x%x", eglGetError());
            *error = buf;
            return {};
        }
        GlTexture t{0, d.width, d.height, Format::R8, image};
        glGenTextures(1, &t.id);
        forget_textures();
        glBindTexture(GL_TEXTURE_2D, t.id);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_NEAREST);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_NEAREST);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
        while (glGetError() != GL_NO_ERROR) {}
        target(GL_TEXTURE_2D, image);
        if (GLenum e = glGetError(); e != GL_NO_ERROR) {
            glDeleteTextures(1, &t.id);
            destroy_image(image);
            char buf[64];
            std::snprintf(buf, sizeof buf, "glEGLImageTargetTexture2DOES: 0x%x", e);
            *error = buf;
            return {};
        }
        TextureH h{next_++};
        textures_[h.id] = t;
        return h;
    }

    FenceH fence() override {
        FenceH h{next_++};
        fences_[h.id] = glFenceSync(GL_SYNC_GPU_COMMANDS_COMPLETE, 0);
        glFlush();  // so the fence reaches the GPU without waiting for the next swap
        return h;
    }
    bool signaled(FenceH h) override {
        auto it = fences_.find(h.id);
        if (it == fences_.end()) return true;
        GLint status = GL_UNSIGNALED;
        glGetSynciv(it->second, GL_SYNC_STATUS, 1, nullptr, &status);
        return status == GL_SIGNALED;
    }
    void destroy(FenceH h) override {
        if (auto it = fences_.find(h.id); it != fences_.end()) {
            glDeleteSync(it->second);
            fences_.erase(it);
        }
    }

    TargetH create_target(const TargetDesc& d) override {
        const auto& color = textures_.at(d.color.id);
        GlTarget t{0, color.width, color.height, bool(d.depth)};
        glGenFramebuffers(1, &t.fbo);
        glBindFramebuffer(GL_FRAMEBUFFER, t.fbo);
        glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, color.id, 0);
        if (d.depth)
            glFramebufferTexture2D(GL_FRAMEBUFFER, GL_DEPTH_ATTACHMENT, GL_TEXTURE_2D, textures_.at(d.depth.id).id, 0);
        GLenum status = glCheckFramebufferStatus(GL_FRAMEBUFFER);
        if (status != GL_FRAMEBUFFER_COMPLETE) ALIA_ERROR("framebuffer incomplete: 0x%x", status);
        TargetH h{next_++};
        targets_[h.id] = t;
        return h;
    }

    PipelineH create_pipeline(const PipelineDesc& d, std::string* error) override {
        GLuint vs = compile(GL_VERTEX_SHADER, d.vertex_source, error);
        if (!vs) return {};
        GLuint fs = compile(GL_FRAGMENT_SHADER, d.fragment_source, error);
        if (!fs) {
            glDeleteShader(vs);
            return {};
        }
        GLuint prog = glCreateProgram();
        glAttachShader(prog, vs);
        glAttachShader(prog, fs);
        for (int i = 0; i < d.attrib_count; i++) {
            char name[16];
            std::snprintf(name, sizeof name, "a_%u", d.attribs[i].location);
            glBindAttribLocation(prog, d.attribs[i].location, name);
        }
        glLinkProgram(prog);
        glDeleteShader(vs);
        glDeleteShader(fs);
        GLint ok = 0;
        glGetProgramiv(prog, GL_LINK_STATUS, &ok);
        if (!ok) {
            char log[2048];
            glGetProgramInfoLog(prog, sizeof log, nullptr, log);
            *error = std::string(d.name) + ": link: " + log;
            glDeleteProgram(prog);
            return {};
        }
        // Fixed conventions (rhi.hpp): "Params" block on binding 0, u_texN on slot N.
        GLuint block = glGetUniformBlockIndex(prog, "Params");
        if (block != GL_INVALID_INDEX) glUniformBlockBinding(prog, block, 0);
        glUseProgram(prog);
        shadow_.program = kUnknown;
        for (int i = 0; i < 4; i++) {
            char name[16];
            std::snprintf(name, sizeof name, "u_tex%d", i);
            GLint loc = glGetUniformLocation(prog, name);
            if (loc >= 0) glUniform1i(loc, i);
        }
        PipelineH h{next_++};
        pipelines_[h.id] = {prog, d};
        return h;
    }

    void destroy(BufferH h) override {
        if (auto it = buffers_.find(h.id); it != buffers_.end()) {
            glDeleteBuffers(1, &it->second.id);  // its bindings go back to 0, and its name may come back
            buffers_.erase(it);
            forget_buffers();
        }
    }
    void destroy(TextureH h) override {
        if (auto it = textures_.find(h.id); it != textures_.end()) {
            forget_textures();
            glDeleteTextures(1, &it->second.id);
            destroy_image(it->second.image);
            textures_.erase(it);
        }
    }
    void destroy(TargetH h) override { if (auto it = targets_.find(h.id); it != targets_.end()) { glDeleteFramebuffers(1, &it->second.fbo); targets_.erase(it); } }
    void destroy(PipelineH h) override {
        if (auto it = pipelines_.find(h.id); it != pipelines_.end()) {
            glDeleteProgram(it->second.program);
            pipelines_.erase(it);
            shadow_.program = kUnknown;
            current_ = nullptr;
        }
    }

    void begin_pass(const PassDesc& d) override {
        forget_state();
        pass_ = d;
        if (d.target) {
            const auto& t = targets_.at(d.target.id);
            glBindFramebuffer(GL_FRAMEBUFFER, t.fbo);
            pass_w_ = t.width;
            pass_h_ = t.height;
            pass_depth_ = t.has_depth;
        } else {
            glBindFramebuffer(GL_FRAMEBUFFER, 0);
            pass_w_ = d.width;
            pass_h_ = d.height;
            pass_depth_ = false;
        }
        set_viewport({0, 0, pass_w_, pass_h_});
        // DontCare clears too: on a tile GPU a clear is free and avoids loading old tiles.
        GLbitfield clear = 0;
        if (d.color_load != LoadOp::Load) {
            glClearColor(d.clear_color[0], d.clear_color[1], d.clear_color[2], d.clear_color[3]);
            clear |= GL_COLOR_BUFFER_BIT;
        }
        if (pass_depth_ && d.depth_load != LoadOp::Load) {
            set_cap(shadow_.depth_mask, true, [](bool on) { glDepthMask(on ? GL_TRUE : GL_FALSE); });
            glClearDepthf(d.clear_depth);
            clear |= GL_DEPTH_BUFFER_BIT;
        }
        glDisable(GL_SCISSOR_TEST);
        if (clear) glClear(clear);
        stats_.passes++;
    }

    void set_viewport(const Viewport& vp) override {
        // API is top-left origin; GL's window coordinates are bottom-left.
        glViewport(vp.x, pass_h_ - vp.y - vp.height, vp.width, vp.height);
    }

    void set_pipeline(PipelineH h) override {
        const auto& p = pipelines_.at(h.id);
        if (&p == current_) return;
        if (shadow_.program != p.program) {
            glUseProgram(p.program);
            shadow_.program = p.program;
        }
        const auto& d = p.desc;
        auto cap = [](GLenum c) { return [c](bool on) { on ? glEnable(c) : glDisable(c); }; };
        set_cap(shadow_.depth_test, d.depth_test, cap(GL_DEPTH_TEST));
        set_cap(shadow_.depth_mask, d.depth_write, [](bool on) { glDepthMask(on ? GL_TRUE : GL_FALSE); });
        set_cap(shadow_.blend, d.alpha_blend, cap(GL_BLEND));
        if (d.alpha_blend) set_cap(shadow_.additive, d.additive, [](bool add) { glBlendFunc(GL_SRC_ALPHA, add ? GL_ONE : GL_ONE_MINUS_SRC_ALPHA); });
        set_cap(shadow_.cull, d.cull_back, cap(GL_CULL_FACE));
        current_ = &p;
        attribs_dirty_ = true;
    }

    void set_vertex_buffer(BufferH h) override {
        const GLuint id = buffers_.at(h.id).id;
        attribs_dirty_ = attribs_dirty_ || id != vertex_buffer_;
        vertex_buffer_ = id;
    }

    void set_instance_buffer(BufferH h, size_t offset) override {
        const GLuint id = buffers_.at(h.id).id;
        attribs_dirty_ = attribs_dirty_ || id != instance_buffer_ || offset != instance_offset_;
        instance_buffer_ = id;
        instance_offset_ = offset;
    }

    void set_index_buffer(BufferH h) override { glBindBuffer(GL_ELEMENT_ARRAY_BUFFER, buffers_.at(h.id).id); }

    void set_texture(int slot, TextureH h) override {
        bind_texture(slot, textures_.at(h.id).id, 0);  // sampler 0: the texture's own filter
    }

    void set_texture(int slot, TextureH h, Filter filter) override {
        const GlTexture& t = textures_.at(h.id);
        bind_texture(slot, t.id, samplers_[(filter == Filter::Linear ? 1 : 0) + (t.wrap == Wrap::Repeat ? 2 : 0) + (t.mipmaps ? 4 : 0)]);
    }

    void set_uniforms(const void* data, size_t size) override {
        bind_buffer(GL_UNIFORM_BUFFER, ubo_);
        glBufferSubData(GL_UNIFORM_BUFFER, 0, GLsizeiptr(std::min(size, kUboSize)), data);
        if (!shadow_.ubo_base) {
            glBindBufferBase(GL_UNIFORM_BUFFER, 0, ubo_);
            shadow_.ubo_base = true;
        }
    }

    void draw(uint32_t count, uint32_t first) override {
        apply_attribs();
        glDrawArrays(GL_TRIANGLES, GLint(first), GLsizei(count));
        stats_.draws++;
        stats_.triangles += count / 3;
    }

    void draw_instanced(uint32_t count, uint32_t instances, uint32_t first) override {
        apply_attribs();
        glDrawArraysInstanced(GL_TRIANGLES, GLint(first), GLsizei(count), GLsizei(instances));
        stats_.draws++;
        stats_.triangles += count / 3 * instances;
    }

    void draw_indexed(uint32_t count, uint32_t first) override {
        apply_attribs();
        glDrawElements(GL_TRIANGLES, GLsizei(count), GL_UNSIGNED_SHORT,
                       reinterpret_cast<const void*>(uintptr_t(first) * 2));
        stats_.draws++;
        stats_.triangles += count / 3;
    }

    void end_pass() override {
        // Tell the driver which attachments needn't be written back to memory.
        GLenum discard[2];
        int n = 0;
        bool fbo = bool(pass_.target);
        if (pass_.color_store == StoreOp::DontCare) discard[n++] = fbo ? GL_COLOR_ATTACHMENT0 : GL_COLOR;
        if (pass_depth_ && pass_.depth_store == StoreOp::DontCare) discard[n++] = fbo ? GL_DEPTH_ATTACHMENT : GL_DEPTH;
        if (n) glInvalidateFramebuffer(GL_FRAMEBUFFER, n, discard);
        current_ = nullptr;
        forget_state();
    }

    void read_pixels(TargetH h, int w, int hgt, uint8_t* rgba) override {
        glBindFramebuffer(GL_FRAMEBUFFER, h ? targets_.at(h.id).fbo : 0);
        std::vector<uint8_t> tmp(size_t(w) * hgt * 4);
        glPixelStorei(GL_PACK_ALIGNMENT, 1);
        glReadPixels(0, 0, w, hgt, GL_RGBA, GL_UNSIGNED_BYTE, tmp.data());
        size_t row = size_t(w) * 4;
        for (int y = 0; y < hgt; y++) std::memcpy(rgba + y * row, &tmp[(hgt - 1 - y) * row], row);
    }

    FrameStats take_stats() override {
        FrameStats s = stats_;
        stats_ = {};
        return s;
    }

    std::string describe() const override {
        auto str = [](GLenum e) { auto* s = glGetString(e); return s ? reinterpret_cast<const char*>(s) : "?"; };
        return std::string(str(GL_RENDERER)) + " | " + str(GL_VERSION);
    }

private:
    static void destroy_image(EGLImageKHR image) {
        if (image == EGL_NO_IMAGE_KHR) return;
        auto destroy = reinterpret_cast<PFNEGLDESTROYIMAGEKHRPROC>(eglGetProcAddress("eglDestroyImageKHR"));
        if (destroy) destroy(eglGetCurrentDisplay(), image);
    }

    // The vertex attributes the pipeline reads, from the buffers set: GL calls only for what differs from the shadow.
    void apply_attribs() {
        if (!attribs_dirty_ || !current_) return;
        const auto& d = current_->desc;
        bool used[kMaxAttribs] = {};
        for (int i = 0; i < d.attrib_count; i++) {
            const auto& a = d.attribs[i];
            Attrib want;
            want.enabled = 1;
            want.divisor = a.per_instance ? 1 : 0;
            want.type = int(a.type);
            want.buffer = a.per_instance ? instance_buffer_ : vertex_buffer_;
            want.stride = GLsizei(a.per_instance ? d.instance_stride : d.stride);
            want.offset = uintptr_t(a.offset + (a.per_instance ? instance_offset_ : 0));
            used[a.location] = true;
            Attrib& have = shadow_.attribs[a.location];
            if (have.enabled != 1) glEnableVertexAttribArray(a.location);
            if (have.divisor != want.divisor) glVertexAttribDivisor(a.location, GLuint(want.divisor));
            if (have.buffer != want.buffer || have.type != want.type || have.stride != want.stride || have.offset != want.offset) {
                bind_buffer(GL_ARRAY_BUFFER, want.buffer);
                const void* off = reinterpret_cast<const void*>(want.offset);
                switch (a.type) {
                case AttribType::Float2: glVertexAttribPointer(a.location, 2, GL_FLOAT, GL_FALSE, want.stride, off); break;
                case AttribType::Float3: glVertexAttribPointer(a.location, 3, GL_FLOAT, GL_FALSE, want.stride, off); break;
                case AttribType::Float4: glVertexAttribPointer(a.location, 4, GL_FLOAT, GL_FALSE, want.stride, off); break;
                case AttribType::UNorm8x4: glVertexAttribPointer(a.location, 4, GL_UNSIGNED_BYTE, GL_TRUE, want.stride, off); break;
                }
            }
            have = want;
        }
        for (int i = 0; i < kMaxAttribs; i++)
            if (!used[i] && shadow_.attribs[i].enabled != 0) {
                glDisableVertexAttribArray(GLuint(i));
                shadow_.attribs[i].enabled = 0;
            }
        attribs_dirty_ = false;
    }

    // State shadowing: what this device last set, so a call setting the same again is skipped. Unknown (kUnknown, -1)
    // after anything that may have changed it behind the shadow; all of it forgotten at each pass's start and end. The
    // device is the only code in the process that calls GL.
    static constexpr GLuint kUnknown = 0xFFFFFFFFu;
    struct Attrib {
        int enabled = -1, divisor = -1, type = -1;
        GLuint buffer = kUnknown;
        GLsizei stride = -1;
        uintptr_t offset = ~uintptr_t(0);
    };
    struct Shadow {
        GLuint program = kUnknown, array_buffer = kUnknown, uniform_buffer = kUnknown;
        int depth_test = -1, depth_mask = -1, blend = -1, additive = -1, cull = -1;
        bool ubo_base = false;
        int active_unit = -1;
        GLuint texture[4] = {kUnknown, kUnknown, kUnknown, kUnknown}, sampler[4] = {kUnknown, kUnknown, kUnknown, kUnknown};
        Attrib attribs[kMaxAttribs];
    };

    template <typename F>
    static void set_cap(int& have, bool want, F&& apply) {
        if (have == int(want)) return;
        apply(want);
        have = int(want);
    }
    void bind_buffer(GLenum target, GLuint id) {
        GLuint* have = target == GL_ARRAY_BUFFER     ? &shadow_.array_buffer
                       : target == GL_UNIFORM_BUFFER ? &shadow_.uniform_buffer
                                                     : nullptr;
        if (have && *have == id) return;
        glBindBuffer(target, id);
        if (have) *have = id;
    }
    void bind_texture(int slot, GLuint tex, GLuint sampler) {
        if (slot < 0 || slot >= 4) {  // not shadowed
            glActiveTexture(GLenum(GL_TEXTURE0 + slot));
            glBindTexture(GL_TEXTURE_2D, tex);
            glBindSampler(GLuint(slot), sampler);
            shadow_.active_unit = slot;
            return;
        }
        if (shadow_.texture[slot] != tex) {
            if (shadow_.active_unit != slot) glActiveTexture(GLenum(GL_TEXTURE0 + slot));
            shadow_.active_unit = slot;
            glBindTexture(GL_TEXTURE_2D, tex);
            shadow_.texture[slot] = tex;
        }
        if (shadow_.sampler[slot] != sampler) {
            glBindSampler(GLuint(slot), sampler);
            shadow_.sampler[slot] = sampler;
        }
    }
    void forget_textures() {  // a glBindTexture outside bind_texture: the active unit's binding changed
        for (GLuint& t : shadow_.texture) t = kUnknown;
    }
    void forget_buffers() {
        shadow_.array_buffer = shadow_.uniform_buffer = kUnknown;
        for (Attrib& a : shadow_.attribs) a = Attrib{};
        attribs_dirty_ = true;
    }
    void forget_state() {
        shadow_ = Shadow{};
        attribs_dirty_ = true;
    }

    static constexpr size_t kUboSize = 1024;
    uint32_t next_ = 1;
    std::unordered_map<uint32_t, GlBuffer> buffers_;
    std::unordered_map<uint32_t, GlTexture> textures_;
    std::unordered_map<uint32_t, GLsync> fences_;
    std::unordered_map<uint32_t, GlTarget> targets_;
    std::unordered_map<uint32_t, GlPipeline> pipelines_;
    GLuint ubo_ = 0, vao_ = 0;
    static constexpr int kSamplers = 8;
    GLuint samplers_[kSamplers] = {};  // [filter + 2 * wrap + 4 * mipmaps]
    PassDesc pass_;
    int pass_w_ = 0, pass_h_ = 0;
    bool pass_depth_ = false;
    const GlPipeline* current_ = nullptr;
    GLuint vertex_buffer_ = 0, instance_buffer_ = 0;
    size_t instance_offset_ = 0;
    bool attribs_dirty_ = true;
    Shadow shadow_;
    FrameStats stats_;
};

}  // namespace

std::unique_ptr<Device> create_gles_device() { return std::make_unique<GlesDevice>(); }

}  // namespace alia::rhi
