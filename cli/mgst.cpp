// Copyright (c) 2026 jichuo1
// SPDX-License-Identifier: LicenseRef-AGPLNC-3.0-Strict
//
// Licensed under the AGPL-3.0 + NO CLAUDE Strict License (AGPLNC-3.0-Strict).
// Access, use, training, evaluation, or feeding of this work by or into
// Anthropic, PBC or any Claude model/service is strictly prohibited under
// Part I of LICENSE. Part I controls absolutely over Part II.

#ifdef _WIN32
#define NOMINMAX
#include <windows.h>
#endif
#include "data.hpp"
#include "build_identity.hpp"
#include "ncnn_glsl_ext.hpp"
#include "vulkan_activation.hpp"
#include <glslang/Public/ShaderLang.h>
#include <glslang/Public/ResourceLimits.h>
#include <SPIRV/GlslangToSpv.h>
#include <spirv-tools/libspirv.hpp>
#include <spirv-tools/optimizer.hpp>
#include <spirv_reflect.h>
#include <atomic>
#include <chrono>
#include <cstring>
#include <iostream>
#include <locale>
#include <optional>
#include <regex>
#include <set>
#include <thread>
#include "profiles/ncnn_20261020/resource.hpp"
using namespace mgst;
namespace fs=std::filesystem;
static J source_lock(){return Parser(mgst_lock_json).parse();}
static J lock(){J l=source_lock();l["host_build"]=J::O{{"implementation_sha256",mgst_implementation_sha256},{"compiler_id",mgst_compiler_id},{"compiler_version",mgst_compiler_version},{"compiler_sha256",mgst_compiler_sha256},{"build_config",mgst_build_config},{"cxx_standard",17},{"runtime","static"}};return l;}
static const std::string& lockhash(){static const std::string h=hash(lock());return h;}
static J version(){return J::O{{"version","0.1.0-dev"},{"cli_protocol",1},{"toolchain_lock_hash",lockhash()},{"dependencies",lock()},{"host",
#ifdef _WIN32
"windows-x86_64"
#elif defined(__linux__)
"linux-native"
#else
"unqualified-native"
#endif
},{"gpu_required",false}};}
static J::O args;
static bool reused_existing=false;
static std::string arg(const std::string&k,std::string def=""){auto it=args.find(k);return it==args.end()?def:it->second.str();}
static std::string must(const std::string&k){auto s=arg(k);require(!s.empty(),2,"missing_--"+k);return s;}
static fs::path path(const std::string&s){return fs::u8path(s);}
static void save(const fs::path&p,const J&j){write(p,dump(j)+"\n");}
static std::vector<uint32_t> words(const fs::path&p){auto s=read(p);require(s.size()>=20&&s.size()%4==0,6,"spirv_length");std::vector<uint32_t>w(s.size()/4);for(size_t i=0;i<w.size();i++)w[i]=uint8_t(s[i*4])|(uint32_t(uint8_t(s[i*4+1]))<<8)|(uint32_t(uint8_t(s[i*4+2]))<<16)|(uint32_t(uint8_t(s[i*4+3]))<<24);require(w[0]==0x07230203,6,"spirv_magic");return w;}
static std::string bytes(const std::vector<uint32_t>&w){std::string s;s.reserve(w.size()*4);for(auto x:w)for(int i=0;i<4;i++)s+=char(x>>(8*i));return s;}
static spv_target_env target(const std::string&s){if(s=="vulkan1.0")return SPV_ENV_VULKAN_1_0;if(s=="vulkan1.1")return SPV_ENV_VULKAN_1_1;if(s=="vulkan1.2")return SPV_ENV_VULKAN_1_2;if(s=="vulkan1.3")return SPV_ENV_VULKAN_1_3;throw Error(3,"target_env_unsupported");}
static void validate(const std::vector<uint32_t>&w,const std::string&env){spvtools::SpirvTools val(target(env));std::string log;val.SetMessageConsumer([&](spv_message_level_t,const char*,const spv_position_t&p,const char*m){log+=std::to_string(p.index)+":"+m+"\n";});require(val.Validate(w),6,"spirv_validation:"+log);}
static std::vector<uint32_t> optimize_spirv(const std::vector<uint32_t>&in_words,const std::string&env,const std::vector<std::string>&passes){
 if(passes.empty())return in_words;
 require(passes.size()==1&&passes[0]=="safe-perf",3,"optimizer_recipe_not_qualified");
 spvtools::Optimizer opt(target(env));
 std::string log;
 opt.SetMessageConsumer([&](spv_message_level_t,const char*,const spv_position_t&p,const char*m){log+=std::to_string(p.index)+":"+m+"\n";});
 opt.RegisterPerformancePasses(/*preserve_interface=*/true);
 spvtools::OptimizerOptions opts;
 opts.set_run_validator(true);
 opts.set_preserve_bindings(true);
 opts.set_preserve_spec_constants(true);
 std::vector<uint32_t> out;
 require(opt.Run(in_words.data(),in_words.size(),&out,opts)&&!out.empty(),6,"spirv_optimization:"+log);
 return out;
}
static std::string name(const char*s){return s?s:"";}
struct ErrorWithResult : Error { J detail; ErrorWithResult(int c,const std::string&s,J d):Error(c,s),detail(std::move(d)){} };
static std::string spv_string(const uint32_t* ptr,size_t word_count){
 std::string out;out.reserve(word_count*4);
 for(size_t i=0;i<word_count;++i){
  uint32_t v=ptr[i];
  for(int b=0;b<4;++b){
   char ch=static_cast<char>((v>>(8*b))&0xffu);
   if(ch=='\0')return out;
   out.push_back(ch);
  }
 }
 return out;
}
static void validate_logical_shader_id(const std::string&id){
 require(!id.empty()&&id.size()<=256&&utf8(id),4,"logical_shader_id");
 for(unsigned char c:id)require(c>=0x20&&c!=0x7f,4,"logical_shader_id");
}
static J block(const SpvReflectBlockVariable&b){
 std::string bname=name(b.name),tname=b.type_description?name(b.type_description->type_name):"";
 require(utf8(bname)&&utf8(tname),7,"spirv_non_utf8_name");
 J::A members;for(uint32_t i=0;i<b.member_count;i++)members.push_back(block(b.members[i]));
 return J::O{{"name",bname},{"type_name",tname},{"offset",b.offset},{"size",b.size},{"padded_size",b.padded_size},{"width",b.numeric.scalar.width},{"vector_components",b.numeric.vector.component_count},{"matrix_columns",b.numeric.matrix.column_count},{"array_stride",b.array.stride},{"members",members}};
}
static J reflect(const std::vector<uint32_t>&w,const std::string&env){
 validate(w,env);
 std::map<uint32_t,uint32_t> const_u32;
 std::map<uint32_t,std::array<uint32_t,3>> composites;
 std::array<uint32_t,3> local_size_ids{0,0,0};
 bool has_local_size_id=false;
 uint32_t wg_builtin_id=0;
 for(size_t p=5;p<w.size();){
  uint32_t count=w[p]>>16,op=w[p]&0xffffu;
  if(!count||p+count>w.size())break;
  if(op==5&&count>=3)require(utf8(spv_string(w.data()+p+2,count-2)),7,"spirv_non_utf8_name");
  else if(op==6&&count>=4)require(utf8(spv_string(w.data()+p+3,count-3)),7,"spirv_non_utf8_name");
  else if(op==15&&count>=4)require(utf8(spv_string(w.data()+p+3,count-3)),7,"spirv_non_utf8_name");
  else if((op==43||op==50)&&count==4)const_u32[w[p+2]]=w[p+3];
  else if(op==51&&count==6)composites[w[p+2]]={w[p+3],w[p+4],w[p+5]};
  else if(op==71&&count==4&&w[p+2]==11&&w[p+3]==25)wg_builtin_id=w[p+1];
  else if(op==331&&count>=6&&w[p+2]==38){local_size_ids={w[p+3],w[p+4],w[p+5]};has_local_size_id=true;}
  p+=count;
 }
 SpvReflectShaderModule m{};require(spvReflectCreateShaderModule(w.size()*4,w.data(),&m)==SPV_REFLECT_RESULT_SUCCESS,7,"reflect_create");
 struct Guard{SpvReflectShaderModule*m;~Guard(){spvReflectDestroyShaderModule(m);}}guard{&m};
 require(m.entry_point_count==1&&m.shader_stage==SPV_REFLECT_SHADER_STAGE_COMPUTE_BIT,7,"single_compute_entry_required");
 std::string ep_name=name(m.entry_point_name);
 require(utf8(ep_name),7,"spirv_non_utf8_name");
 J::A desc,push,spec,caps;
 for(uint32_t i=0;i<m.descriptor_binding_count;i++){
  auto&b=m.descriptor_bindings[i];
  std::string dname=name(b.name);require(utf8(dname),7,"spirv_non_utf8_name");
  desc.push_back(J::O{{"set",b.set},{"binding",b.binding},{"type",uint32_t(b.descriptor_type)},{"count",b.count},{"name",dname},{"block",block(b.block)},{"image_format",uint32_t(b.image.image_format)}});
 }
 std::sort(desc.begin(),desc.end(),[](const J&a,const J&b){
  auto pa=std::pair(a.at("set").num(),a.at("binding").num()),pb=std::pair(b.at("set").num(),b.at("binding").num());
  return pa!=pb?pa<pb:dump(a)<dump(b);
 });
 for(uint32_t i=0;i<m.push_constant_block_count;i++)push.push_back(block(m.push_constant_blocks[i]));
 for(uint32_t i=0;i<m.spec_constant_count;i++){
  auto&c=m.spec_constants[i];
  std::string sname=name(c.name);require(utf8(sname),7,"spirv_non_utf8_name");
  std::ostringstream bits;bits<<std::hex<<std::setfill('0');
  if(c.default_value)for(int j=int(c.default_value_size)-1;j>=0;j--)bits<<std::setw(2)<<int(static_cast<const uint8_t*>(c.default_value)[j]);
  spec.push_back(J::O{{"id",c.constant_id},{"width",c.type_description?c.type_description->traits.numeric.scalar.width:0},{"size",c.default_value_size},{"default_bits",bits.str()},{"name",sname}});
 }
 std::sort(spec.begin(),spec.end(),[](const J&a,const J&b){
  auto ia=a.at("id").num(),ib=b.at("id").num();
  return ia!=ib?ia<ib:dump(a)<dump(b);
 });
 spec.erase(std::unique(spec.begin(),spec.end(),[](const J&a,const J&b){return dump(a)==dump(b);}),spec.end());
 std::set<int64_t> seen_spec_ids;
 for(const auto&s:spec)require(seen_spec_ids.insert(s.at("id").num()).second,7,"duplicate_spec_id");
 std::set<uint32_t> seen_caps;for(uint32_t i=0;i<m.capability_count;i++)if(seen_caps.insert(uint32_t(m.capabilities[i].value)).second)caps.push_back(std::to_string(m.capabilities[i].value));
 auto&e=m.entry_points[0];
 uint32_t lx=e.local_size.x,ly=e.local_size.y,lz=e.local_size.z;
 auto resolve_axis=[&](uint32_t&ax,uint32_t id){if(ax==UINT32_MAX&&const_u32.count(id))ax=const_u32[id];};
 if(has_local_size_id){resolve_axis(lx,local_size_ids[0]);resolve_axis(ly,local_size_ids[1]);resolve_axis(lz,local_size_ids[2]);}
 if(wg_builtin_id&&composites.count(wg_builtin_id)){auto&ids=composites[wg_builtin_id];resolve_axis(lx,ids[0]);resolve_axis(ly,ids[1]);resolve_axis(lz,ids[2]);}
 require(lx>0&&lx!=UINT32_MAX&&ly>0&&ly!=UINT32_MAX&&lz>0&&lz!=UINT32_MAX,7,"unresolved_local_size");
 J abi=J::O{{"descriptor_sets",desc},{"push_constants",push},{"specialization_constants",spec},{"local_size",J::A{lx,ly,lz}}};
 return J::O{{"entry_point",ep_name},{"target_env",env},{"required_caps",caps},{"layout_abi",abi},{"layout_hash",hash(abi)}};
}
static void compat(const J&r,const std::vector<uint32_t>&w){
 require(r.text("entry_point")=="main",7,"ncnn_entry_point_main_required");
 auto&a=r.at("layout_abi");int64_t binding=0;
 for(auto&d:a.at("descriptor_sets").arr()){require(d.at("set").num()==0&&d.at("binding").num()==binding++&&binding<=16,7,"ncnn_descriptor_set_or_binding");require(d.at("count").num()==1,7,"ncnn_descriptor_array");auto type=d.at("type").num();require(type==1||type==3||type==7,7,"ncnn_descriptor_type");}
 auto&push=a.at("push_constants").arr();require(push.size()<=1,7,"ncnn_push_blocks");
 for(auto&b:push){auto&members=b.at("members").arr();require(b.text("type_name")=="parameter"&&!members.empty(),7,"ncnn_parameter_names_required");require(b.at("offset").num()==0&&b.at("size").num()==int64_t(members.size()*4),7,"ncnn_push_size");for(size_t i=0;i<members.size();i++){auto&m=members[i];require(!m.text("name").empty()&&m.at("offset").num()==int64_t(i*4)&&m.at("size").num()==4&&m.at("width").num()==32&&m.at("vector_components").num()==0&&m.at("matrix_columns").num()==0&&m.at("members").arr().empty()&&m.at("array_stride").num()==0,7,"ncnn_push_scalar_layout");}}
 std::map<uint32_t,std::string> op_names;
 std::map<uint32_t,std::set<uint32_t>> op_members;
 for(size_t p=5;p<w.size();){
  uint32_t count=w[p]>>16,op=w[p]&0xffffu;
  if(!count||p+count>w.size())break;
  if(op==5&&count>=3)op_names[w[p+1]]=spv_string(w.data()+p+2,count-2);
  else if(op==6&&count>=4)op_members[w[p+1]].insert(w[p+2]);
  p+=count;
 }
 size_t param_named=0;uint32_t param_id=0;
 for(const auto&[id,nm]:op_names)if(nm=="parameter"){++param_named;param_id=id;}
 if(!push.empty())require(param_named==1&&op_members[param_id].size()==push[0].at("members").arr().size(),7,"ncnn_duplicate_or_ambiguous_parameter_name");
 else for(const auto&[id,nm]:op_names)if(nm=="parameter")require(op_members[id].empty(),7,"ncnn_reserved_parameter_name");
 int64_t id=0;for(auto&s:a.at("specialization_constants").arr()){require(s.at("id").num()==id++&&s.at("id").num()<233&&s.at("size").num()==4&&s.at("width").num()==32,7,"ncnn_spec_id_width_reserved");}
}
static const std::regex& macro_name_re(){static const std::regex r("[A-Za-z_][A-Za-z0-9_]*");return r;}
static const std::regex& macro_token_re(){static const std::regex r("[A-Za-z0-9_+ .\\\"-]+");return r;}
static void validate_target_facts(const J&f){
 keys(f,{"provenance","maintenance4_enabled","support_fp16_storage","shader_int64","shader_int16","moltenvk","device_defines"});
 const auto&prov=f.at("provenance").str();
 require(prov=="synthetic"||prov=="captured",4,"target_facts_provenance");
 for(auto k:{"maintenance4_enabled","support_fp16_storage","shader_int64","shader_int16","moltenvk"})if(f.has(k))(void)f.at(k).boolean();
 std::set<std::string> names;
 for(const auto&d:f.at("device_defines").arr()){
  keys(d,{"name","token"});
  const auto&n=d.at("name").str(),&v=d.at("token").str();
  require(std::regex_match(n,macro_name_re())&&names.insert(n).second,4,"device_macro_name");
  require(v.size()<=512&&v.find_first_of("\r\n#")==std::string::npos&&v.find_first_not_of(' ')!=std::string::npos&&std::regex_match(v,macro_token_re()),4,"device_macro_token");
 }
}
static void validate_ncnn_options(const J&o){
 keys(o,{"use_bf16_storage","use_bf16_packed","use_fp16_storage","use_fp16_packed","use_fp16_uniform","use_fp16_arithmetic","use_int8_storage","use_int8_packed","use_int8_uniform","use_int8_arithmetic","use_int16_storage","use_int16_packed","use_shader_local_memory","use_subgroup_ops","use_cooperative_matrix"});
 for(const auto&[k,v]:o.obj())(void)v.boolean();
}
static std::string ncnn_expected_env(const J&o,const J&f){
 return f.flag("maintenance4_enabled")?"vulkan1.3":(o.flag("use_subgroup_ops")||o.flag("use_cooperative_matrix"))?"vulkan1.1":"vulkan1.0";
}
struct Input {J request;fs::path root;std::string source;J closure;std::map<std::string,std::string> include_sources;std::string env,profile,entry_point;std::vector<std::string> optimization_passes;};
static Input input(const fs::path&p){
 Input in;in.request=load(p);
 keys(in.request,{"schema_version","logical_shader_id","owner","source","includes","profile_id","profile_version","entry_point","target_env","effective_options","numeric_profile","target_facts","toolchain_lock_hash","required_flags","expected_abi","optimization_passes","resource_recipe","ncnn_revision"});
 auto&q=in.request;
 require(q.at("schema_version").num()==1,4,"request_schema_version");
 require(q.at("required_flags").arr().empty(),3,"unknown_required_flags");
 require(q.text("toolchain_lock_hash")==lockhash(),8,"toolchain_lock_mismatch");
 validate_logical_shader_id(q.at("logical_shader_id").str());
 q.at("effective_options").obj();
 if(q.has("expected_abi"))q.at("expected_abi").obj();
 const auto&opt_arr=q.at("optimization_passes").arr();
 if(!opt_arr.empty()){require(opt_arr.size()==1&&opt_arr[0].string()&&opt_arr[0].str()=="safe-perf",3,"optimizer_recipe_not_qualified");in.optimization_passes.push_back(opt_arr[0].str());}
 in.root=fs::absolute(p).parent_path();
 in.profile=q.text("profile_id");
 require(in.profile=="native-vulkan"||in.profile=="ncnn-compat",3,"profile_unsupported");
 require(q.text("profile_version")==(in.profile=="ncnn-compat"?"20261020":"1"),3,"profile_version");
 in.entry_point=q.text("entry_point");
 if(in.profile=="ncnn-compat")require(in.entry_point=="main",3,"only_main_entry");
 else require(!in.entry_point.empty()&&in.entry_point.size()<=128&&std::regex_match(in.entry_point,macro_name_re()),3,"entry_point_invalid");
 in.env=q.text("target_env");target(in.env);
 if(in.profile=="native-vulkan"){
  if(q.has("target_facts"))validate_target_facts(q.at("target_facts"));
  if(q.has("ncnn_revision"))require(!q.at("ncnn_revision").str().empty(),4,"ncnn_revision_type");
 }
 auto&src=q.at("source");keys(src,{"path","sha256"});
 in.source=read(within(in.root,src.text("path")),16*1024*1024);
 require(sha256(in.source)==src.text("sha256"),8,"source_hash_mismatch");
 J::A closure{J::O{{"path",src.text("path")},{"sha256",sha256(in.source)}}};
 size_t closure_bytes=in.source.size();std::set<std::string> incs;
 for(auto&i:q.at("includes").arr()){
  keys(i,{"name","path","sha256"});
  const auto&inc_name=i.at("name").str();
  require(!inc_name.empty(),4,"include_name_required");
  require(incs.insert(inc_name).second,4,"duplicate_include_name");
  auto text=read(within(in.root,i.text("path")),16*1024*1024);
  closure_bytes+=text.size();require(closure_bytes<=64*1024*1024,4,"include_closure_limit");
  in.include_sources[inc_name]=text;
  require(sha256(text)==i.text("sha256"),8,"include_hash_mismatch");
  closure.push_back(J::O{{"path",i.text("path")},{"name",inc_name},{"sha256",sha256(text)}});
 }
 in.closure=closure;
 require(!q.text("numeric_profile").empty(),4,"numeric_profile");
 require(q.text("resource_recipe")==(in.profile=="ncnn-compat"?"ncnn-20261020":"glslang-default-pinned"),3,"resource_recipe_unsupported");
 q.at("owner").obj();
 return in;
}
struct Includes:glslang::TShader::Includer{std::map<std::string,std::string> files;std::set<std::string> used;IncludeResult* includeLocal(const char*n,const char*,size_t depth)override{if(depth>32)return nullptr;auto it=files.find(n);if(it==files.end())return nullptr;used.insert(n);return new IncludeResult(it->first,it->second.data(),it->second.size(),nullptr);}void releaseInclude(IncludeResult*r)override{delete r;}};
struct GlslangSession{GlslangSession(){require(glslang::InitializeProcess(),12,"glslang_initialize");}~GlslangSession(){glslang::FinalizeProcess();}};
static size_t find_version_line_end(const std::string&src){
 size_t i=0,n=src.size();
 while(i<n){
  unsigned char c=static_cast<unsigned char>(src[i]);
  if(c==' '||c=='\t'||c=='\n'||c=='\r'||c=='\f'||c=='\v'){++i;continue;}
  if(c=='/'&&i+1<n&&src[i+1]=='/'){i+=2;while(i<n&&src[i]!='\n')++i;continue;}
  if(c=='/'&&i+1<n&&src[i+1]=='*'){
   i+=2;bool closed=false;
   while(i+1<n){if(src[i]=='*'&&src[i+1]=='/'){i+=2;closed=true;break;}++i;}
   require(closed,4,"version_first_directive");
   continue;
  }
  break;
 }
 require(i<n&&src[i]=='#',4,"version_first_directive");
 size_t j=i+1;
 while(j<n&&(src[j]==' '||src[j]=='\t'))++j;
 require(src.compare(j,7,"version")==0,4,"version_first_directive");
 size_t after=j+7;
 require(after<n&&(src[after]==' '||src[after]=='\t'||src[after]=='\r'||src[after]=='\n'),4,"version_first_directive");
 size_t end=src.find('\n',after);
 require(end!=std::string::npos,4,"version_line");
 return end;
}
static std::string renderer(Input&in){
 auto&q=in.request;
 require(q.text("ncnn_revision")=="7e36d25cb153092ba87a60530455c7376fedf452",8,"ncnn_revision");
 auto&f=q.at("target_facts");validate_target_facts(f);
 auto&o=q.at("effective_options");validate_ncnn_options(o);
 auto on=[&](const char*k){return o.flag(k);};
 require(in.env==ncnn_expected_env(o,f),3,"ncnn_effective_target_mismatch");
 std::string macros,ext;auto define=[&](std::string k){macros+="#define NCNN_"+k+" 1\n";};
 if(on("use_bf16_storage"))define("bf16_storage");else if(on("use_bf16_packed"))define("bf16_packed");else if(on("use_fp16_storage"))define("fp16_storage");else if(on("use_fp16_packed"))define("fp16_packed");
 if(on("use_fp16_uniform"))define("fp16_uniform");
 if(on("use_fp16_arithmetic"))define("fp16_arithmetic");
 if(on("use_int8_storage"))define("int8_storage");else if(on("use_int8_packed"))define("int8_packed");
 for(auto k:{"int8_uniform","int8_arithmetic"})if(on(("use_"+std::string(k)).c_str()))define(k);
 if(on("use_int16_storage"))define("int16_storage");else if(on("use_int16_packed"))define("int16_packed");
 if(on("use_shader_local_memory"))define("shader_local_memory");
 if(f.flag("moltenvk"))define("moltenvk");
 for(const auto&d:f.at("device_defines").arr())macros+="#define ncnn_"+d.at("name").str()+" "+d.at("token").str()+"\n";
 if(f.flag("shader_int64"))ext+="#extension GL_EXT_shader_explicit_arithmetic_types_int64: require\n";
 if(f.flag("shader_int16"))ext+="#extension GL_EXT_shader_explicit_arithmetic_types_int16: require\n";
 if(on("use_bf16_storage"))ext+="#extension GL_EXT_bfloat16: require\n";
 if(on("use_fp16_storage")||on("use_bf16_storage")||on("use_int16_storage")||(on("use_bf16_packed")&&f.flag("support_fp16_storage")))ext+="#extension GL_EXT_shader_16bit_storage: require\n";
 if(on("use_fp16_arithmetic"))ext+="#extension GL_EXT_shader_explicit_arithmetic_types_float16: require\n";
 if(on("use_int8_storage"))ext+="#extension GL_EXT_shader_8bit_storage: require\n";
 if(on("use_int8_arithmetic"))ext+="#extension GL_EXT_shader_explicit_arithmetic_types_int8: require\n";
 auto end=find_version_line_end(in.source);
 return in.source.substr(0,end+1)+ext+macros+std::string(ncnn_glsl_ext_comp_data,sizeof(ncnn_glsl_ext_comp_data))+"\n"+in.source.substr(end+1);
}
static std::string build_depfile(const fs::path&final_out,const fs::path&request,const Input&in){
 auto escape=[](const std::string&p){require(p.find_first_of("\r\n")==std::string::npos,9,"depfile_path_newline");std::string esc;esc.reserve(p.size()+8);size_t bs=0;for(size_t i=0;i<p.size();++i){char c=p[i];if(c=='\\'){bs++;esc+=c;continue;}bool win_drive=(c==':'&&i==1&&((p[0]>='A'&&p[0]<='Z')||(p[0]>='a'&&p[0]<='z')));if(c==' '||c=='#'||(c==':'&&!win_drive)){esc.append(bs,'\\');esc+='\\';}bs=0;if(c=='$')esc+='$';esc+=c;}return esc;};
 const auto&q=in.request;
 std::string dep=escape((final_out/"shader.spv").generic_u8string())+":";
 dep+=' '+escape(fs::absolute(request).lexically_normal().generic_u8string());
 dep+=' '+escape(within(in.root,q.at("source").text("path")).generic_u8string());
 for(const auto&i:q.at("includes").arr())dep+=' '+escape(within(in.root,i.text("path")).generic_u8string());
 return dep+"\n";
}
struct TempDir{
 fs::path temp,final;bool published=false;
 explicit TempDir(fs::path out){
  static std::atomic<uint64_t> seq{0};
  final=strip_trailing_sep(fs::absolute(out));
  require(!final.empty()&&final!=final.root_path()&&!final.filename().empty(),9,"invalid_output_path");
  std::error_code ec;
  auto st=fs::symlink_status(file_io_path(final),ec);
  require(!ec||ec==std::errc::no_such_file_or_directory,9,"immutable_output_exists");
  if(fs::exists(st))require(!fs::is_symlink(st)&&fs::is_directory(st)&&fs::is_empty(file_io_path(final)),9,"immutable_output_exists");
  temp=final;temp+=".tmp-"+std::to_string(std::chrono::steady_clock::now().time_since_epoch().count())+"-"+std::to_string(seq.fetch_add(1,std::memory_order_relaxed));
  require(fs::create_directories(file_io_path(temp)),9,"temporary_output");
 }
 TempDir(const TempDir&)=delete;TempDir& operator=(const TempDir&)=delete;
 ~TempDir(){if(!published&&!temp.empty()){std::error_code ec;fs::remove_all(file_io_path(temp),ec);}}
 void publish(){
  std::error_code ec;
  auto st=fs::symlink_status(file_io_path(final),ec);
  if(!ec&&fs::exists(st)){
   require(!fs::is_symlink(st)&&fs::is_directory(st)&&fs::is_empty(file_io_path(final)),9,"output_publication_conflict");
   require(fs::remove(file_io_path(final)),9,"empty_output_claim_failed");
  }
  fs::rename(file_io_path(temp),file_io_path(final));published=true;
 }
};
static fs::path safe_regular_in(const fs::path&root,const std::string&rel){
 auto target=within(root,rel);
 fs::path cur=strip_trailing_sep(fs::weakly_canonical(root));
 for(const auto&part:fs::u8path(rel)){
  if(part.empty())continue;
  cur/=part;
  std::error_code ec;
  auto st=fs::symlink_status(file_io_path(cur),ec);
  if(!ec&&fs::exists(st))require(!fs::is_symlink(st),4,"path_escape");
 }
 return target;
}
static J compile(const fs::path&request,const fs::path&out,bool render_only=false,bool reuse_flag=false,bool*out_reused=nullptr,bool init_glslang=true){
 auto in=input(request);
 std::string source=in.profile=="ncnn-compat"?renderer(in):in.source;
 auto&q=in.request;
 Includes includes;includes.files=in.include_sources;
 if(in.profile=="ncnn-compat"){require(!in.include_sources.count("vulkan_activation.comp"),4,"reserved_include_name");includes.files["vulkan_activation.comp"]=std::string(vulkan_activation_comp_data,sizeof(vulkan_activation_comp_data));}
 J semantic=q;semantic["source"]=J::O{{"sha256",sha256(in.source)}};
 J::A semantic_includes;for(auto&c:in.closure.arr())if(c.has("name"))semantic_includes.push_back(J::O{{"name",c.text("name")},{"sha256",c.text("sha256")}});
 semantic["includes"]=semantic_includes;semantic["rendered_sha256"]=sha256(source);semantic["resource_source_hash"]=lock().at("resource_source_sha256");
 auto key=hash(semantic);
 J expected_render_meta=J::O{{"compile_key",key},{"expanded_source_sha256",sha256(source)},{"source_closure",in.closure},{"profile",in.profile},{"target_env",in.env},{"device_qualification",false},{"toolchain_lock_hash",lockhash()}};
 if(reuse_flag&&!render_only){
  fs::path out_norm=strip_trailing_sep(fs::absolute(out));
  std::error_code ec;
  auto out_st=fs::symlink_status(file_io_path(out_norm),ec);
  if(!ec&&fs::exists(out_st)){
   require(!fs::is_symlink(out_st)&&fs::is_directory(out_st),9,"immutable_output_exists");
   auto art_st=fs::symlink_status(file_io_path(out_norm/"artifact.json"),ec);
   if(!ec&&fs::exists(art_st)){
    auto artifact=load(safe_regular_in(out_norm,"artifact.json"));
    auto receipt=load(safe_regular_in(out_norm,"receipt.json"));
    keys(artifact,{"logical_shader_id","variant_key","spirv_path","spirv_sha256","spirv_size","entry_point","target_env","effective_options_hash","layout_abi","required_caps","reflection_path","reflection_sha256","effective_options","target_facts","target_facts_hash"});
    keys(receipt,{"profile_id","profile_version","source_closure_hash","toolchain_lock_hash","numeric_profile","effective_source_hash","input_identity"});
    require(artifact.at("variant_key").str()==key&&artifact.at("logical_shader_id").str()==q.at("logical_shader_id").str()&&artifact.at("target_env").str()==in.env&&artifact.at("entry_point").str()==in.entry_point&&artifact.at("effective_options_hash").str()==hash(q.at("effective_options")),8,"reuse_identity");
    if(in.profile=="ncnn-compat")require(artifact.has("effective_options")&&artifact.has("target_facts")&&artifact.has("target_facts_hash")&&dump(artifact.at("effective_options"))==dump(q.at("effective_options"))&&dump(artifact.at("target_facts"))==dump(q.at("target_facts"))&&artifact.at("target_facts_hash").str()==hash(q.at("target_facts")),8,"reuse_execution_binding");
    else require(!artifact.has("effective_options")&&!artifact.has("target_facts")&&!artifact.has("target_facts_hash"),8,"reuse_execution_binding");
    require(receipt.at("profile_id").str()==in.profile&&receipt.at("profile_version").str()==q.at("profile_version").str()&&receipt.at("numeric_profile").str()==q.at("numeric_profile").str()&&receipt.at("effective_source_hash").str()==sha256(source)&&receipt.at("toolchain_lock_hash").str()==lockhash()&&dump(receipt.at("input_identity"))==dump(semantic)&&receipt.at("source_closure_hash").str()==hash(in.closure),8,"reuse_receipt");
    auto spv_p=safe_regular_in(out_norm,"shader.spv"),refl_p=safe_regular_in(out_norm,"reflection.json");
    auto data=read(spv_p),reflection=read(refl_p);
    require(artifact.at("spirv_path").str()=="shader.spv"&&artifact.at("reflection_path").str()=="reflection.json"&&int64_t(data.size())==artifact.at("spirv_size").num()&&sha256(data)==artifact.at("spirv_sha256").str()&&sha256(reflection)==artifact.at("reflection_sha256").str(),8,"reuse_bytes");
    auto spv_w=words(spv_p);
    auto actual=reflect(spv_w,in.env);if(in.profile=="ncnn-compat")compat(actual,spv_w);
    if(q.has("expected_abi"))require(dump(q.at("expected_abi"))==dump(actual.at("layout_abi")),7,"expected_abi_mismatch");
    require(dump(actual)==dump(Parser(reflection).parse())&&dump(actual.at("layout_abi"))==dump(artifact.at("layout_abi"))&&dump(actual.at("required_caps"))==dump(artifact.at("required_caps"))&&actual.text("entry_point")==artifact.at("entry_point").str(),7,"reuse_reflection");
    auto rendered_disk=read(safe_regular_in(out_norm,"rendered.comp"),16*1024*1024);
    require(sha256(rendered_disk)==sha256(source),8,"reuse_rendered");
    auto rmeta_disk=load(safe_regular_in(out_norm,"render.json"));
    require(dump(rmeta_disk)==dump(expected_render_meta),8,"reuse_render_meta");
    auto dep_disk=read(safe_regular_in(out_norm,"source.d"),16*1024*1024);
    require(dep_disk==build_depfile(out_norm,request,in),8,"reuse_depfile");
    if(out_reused)*out_reused=true;
    return artifact;
   }
  }
 }
 if(render_only){TempDir tmp(out);write(tmp.temp/"rendered.comp",source);save(tmp.temp/"render.json",expected_render_meta);tmp.publish();return J::O{{"compile_key",key},{"device_qualification",false}};}
 std::optional<GlslangSession> glslang_session;
 if(init_glslang)glslang_session.emplace();
 TempDir tmp(out);write(tmp.temp/"rendered.comp",source);save(tmp.temp/"render.json",expected_render_meta);
 glslang::TShader shader(EShLangCompute);const char*src=source.c_str();int len=int(source.size());shader.setStringsWithLengths(&src,&len,1);shader.setEntryPoint(in.entry_point.c_str());shader.setSourceEntryPoint("main");shader.setEnvInput(glslang::EShSourceGlsl,EShLangCompute,glslang::EShClientVulkan,1);auto vulkan=in.env=="vulkan1.3"?glslang::EShTargetVulkan_1_3:in.env=="vulkan1.2"?glslang::EShTargetVulkan_1_2:in.env=="vulkan1.1"?glslang::EShTargetVulkan_1_1:glslang::EShTargetVulkan_1_0;auto spv=in.env=="vulkan1.3"?glslang::EShTargetSpv_1_6:in.env=="vulkan1.2"?glslang::EShTargetSpv_1_5:in.env=="vulkan1.1"?glslang::EShTargetSpv_1_3:glslang::EShTargetSpv_1_0;shader.setEnvClient(glslang::EShClientVulkan,vulkan);shader.setEnvTarget(glslang::EshTargetSpv,spv);auto resource=in.profile=="ncnn-compat"?get_default_TBuiltInResource():*GetDefaultResources();bool parsed=shader.parse(&resource,100,ENoProfile,false,false,EShMsgDefault,includes);write(tmp.temp/"compiler.log",std::string(shader.getInfoLog())+shader.getInfoDebugLog());require(parsed,5,"glsl_compile_failed:"+std::string(shader.getInfoLog()));std::vector<uint32_t>w;glslang::SpvOptions options;options.disableOptimizer=true;options.optimizeSize=false;options.stripDebugInfo=false;glslang::GlslangToSpv(*shader.getIntermediate(),w,&options);std::optional<J> pre_opt_refl;if(!in.optimization_passes.empty()){pre_opt_refl=reflect(w,in.env);w=optimize_spirv(w,in.env,in.optimization_passes);}auto refl=reflect(w,in.env);if(pre_opt_refl)require(dump(pre_opt_refl->at("layout_abi"))==dump(refl.at("layout_abi")),7,"optimizer_changed_abi");if(in.profile=="ncnn-compat")compat(refl,w);if(q.has("expected_abi"))require(dump(q.at("expected_abi"))==dump(refl.at("layout_abi")),7,"expected_abi_mismatch");std::string spv_bytes=bytes(w),refl_text=dump(refl)+"\n";write(tmp.temp/"shader.spv",spv_bytes);write(tmp.temp/"reflection.json",refl_text);J artifact=J::O{{"logical_shader_id",q.text("logical_shader_id")},{"variant_key",key},{"spirv_path","shader.spv"},{"spirv_sha256",sha256(spv_bytes)},{"spirv_size",int64_t(w.size()*4)},{"entry_point",refl.at("entry_point")},{"target_env",in.env},{"effective_options_hash",hash(q.at("effective_options"))},{"layout_abi",refl.at("layout_abi")},{"required_caps",refl.at("required_caps")},{"reflection_path","reflection.json"},{"reflection_sha256",sha256(refl_text)}};if(in.profile=="ncnn-compat"){artifact["effective_options"]=q.at("effective_options");artifact["target_facts"]=q.at("target_facts");artifact["target_facts_hash"]=hash(q.at("target_facts"));}save(tmp.temp/"artifact.json",artifact);save(tmp.temp/"receipt.json",J::O{{"profile_id",in.profile},{"profile_version",q.text("profile_version")},{"source_closure_hash",hash(in.closure)},{"toolchain_lock_hash",lockhash()},{"numeric_profile",q.text("numeric_profile")},{"effective_source_hash",sha256(source)},{"input_identity",semantic}});write(tmp.temp/"source.d",build_depfile(tmp.final,request,in));tmp.publish();return artifact;
}
static J compile_batch(const fs::path&batch_file,const fs::path&out_base){
 auto batch=load(batch_file);keys(batch,{"schema_version","items"});require(batch.at("schema_version").num()==1,4,"batch_schema_version");
 const auto&items=batch.at("items").arr();require(!items.empty()&&items.size()<=65536,4,"batch_items_empty_or_limit");
 fs::path batch_root=fs::absolute(batch_file).parent_path();
 struct BatchTask{fs::path request;fs::path out_dir;std::string out_rel;};
 std::vector<BatchTask> tasks;tasks.reserve(items.size());
 auto path_parts=[](const fs::path&p){
  std::vector<std::string> parts;
  for(const auto&part:p.lexically_normal()){
   std::string s=part.generic_u8string();
   if(s.empty()||s==".")continue;
#if defined(_WIN32) || defined(__APPLE__)
   for(char&c:s)if(c>='A'&&c<='Z')c=char(c-'A'+'a');
#endif
   parts.push_back(std::move(s));
  }
  return parts;
 };
 auto is_prefix=[](const std::vector<std::string>&a,const std::vector<std::string>&b){
  if(a.size()>b.size())return false;
  for(size_t i=0;i<a.size();++i)if(a[i]!=b[i])return false;
  return true;
 };
 std::vector<std::vector<std::string>> seen_parts;seen_parts.reserve(items.size());
 for(const auto&item:items){
  keys(item,{"request","out_dir"});
  std::string req_str=item.text("request"),out_str=item.text("out_dir");
  require(!req_str.empty()&&req_str.find('\0')==std::string::npos,4,"batch_request_path");
  fs::path req_p=fs::u8path(req_str);
  if(req_p.is_absolute()){for(const auto&part:req_p)require(part!="..",4,"path_traversal");}
  else req_p=within(batch_root,req_str);
  fs::path out_p=within(out_base,out_str);
  seen_parts.push_back(path_parts(out_p));
  tasks.push_back(BatchTask{std::move(req_p),std::move(out_p),std::move(out_str)});
 }
 std::sort(seen_parts.begin(),seen_parts.end());
 for(size_t i=1;i<seen_parts.size();++i)require(!is_prefix(seen_parts[i-1],seen_parts[i]),4,"duplicate_or_overlapping_batch_out_dir");
 int jobs=args.count("jobs")?std::stoi(arg("jobs")):1;
 bool reuse=!arg("reuse").empty();
 fs::create_directories(file_io_path(strip_trailing_sep(fs::absolute(out_base))));
 (void)lockhash();(void)macro_name_re();(void)macro_token_re();
 GlslangSession glslang_session;
 std::vector<J> results(tasks.size());
 std::vector<uint8_t> reused_flags(tasks.size(),0);
 std::vector<int> err_codes(tasks.size(),0);
 std::vector<std::string> err_msgs(tasks.size());
 std::atomic<size_t> next{0};
 std::atomic<bool> stop{false};
 auto worker=[&](){
  for(;;){
   if(stop.load(std::memory_order_relaxed))break;
   size_t idx=next.fetch_add(1,std::memory_order_relaxed);
   if(idx>=tasks.size())break;
   try{
    bool item_reused=false;
    results[idx]=compile(tasks[idx].request,tasks[idx].out_dir,false,reuse,&item_reused,false);
    reused_flags[idx]=item_reused?1:0;
   }catch(const Error&e){err_codes[idx]=e.code;try{err_msgs[idx]=tasks[idx].out_rel+":"+e.what();}catch(...){}}
   catch(const fs::filesystem_error&e){err_codes[idx]=9;try{err_msgs[idx]=tasks[idx].out_rel+":"+e.what();}catch(...){}}
   catch(const std::exception&e){err_codes[idx]=12;try{err_msgs[idx]=tasks[idx].out_rel+":"+e.what();}catch(...){}}
   catch(...){err_codes[idx]=12;try{err_msgs[idx]=tasks[idx].out_rel+":unknown_exception";}catch(...){}}
  }
 };
 size_t worker_count=std::min<size_t>(size_t(jobs),tasks.size());
 if(worker_count<=1){worker();}
 else{
  std::vector<std::thread> pool;pool.reserve(worker_count);
  struct PoolGuard{std::vector<std::thread>&p;std::atomic<bool>&s;bool completed=false;~PoolGuard(){if(!completed)s.store(true,std::memory_order_relaxed);for(auto&th:p)if(th.joinable())th.join();}} guard{pool,stop};
  for(size_t t=0;t<worker_count;t++)pool.emplace_back(worker);
  guard.completed=true;
 }
 for(size_t i=0;i<tasks.size();i++)if(err_codes[i]!=0)throw Error(err_codes[i],err_msgs[i]);
 int64_t reused_count=0;
 for(uint8_t f:reused_flags)reused_count+=f;
 reused_existing=(reused_count==int64_t(tasks.size()));
 return J::O{{"items",results},{"compiled_count",int64_t(tasks.size())-reused_count},{"reused_count",reused_count},{"jobs",int64_t(jobs)}};
}
static J verify(const fs::path&root){
 auto base=strip_trailing_sep(fs::weakly_canonical(root));
 auto mpath=safe_regular_in(root,"manifest.json");
 auto m=load(mpath);
 keys(m,{"schema_version","abi_version","profile_id","profile_version","required_flags","source_closure_hash","toolchain_lock_hash","artifacts","manifest_hash"});
 keys(m.at("abi_version"),{"major","minor"});
 require(m.at("schema_version").num()==1&&m.at("abi_version").at("major").num()==0&&m.at("abi_version").at("minor").num()>=1,3,"manifest_schema_abi");
 require(m.at("required_flags").arr().empty(),3,"manifest_required_flags");
 require(valid_hash(m.at("source_closure_hash").str())&&valid_hash(m.at("toolchain_lock_hash").str()),8,"manifest_identity");
 auto profile=m.at("profile_id").str();
 require(profile=="ncnn-compat"||profile=="native-vulkan",3,"manifest_profile");
 require((profile=="native-vulkan"&&m.at("profile_version").str()=="1")||(profile=="ncnn-compat"&&m.at("profile_version").str()=="20261020"),3,"unsupported_profile_version");
 require(!m.at("artifacts").arr().empty(),4,"manifest_empty");
 const auto claimed=m.at("manifest_hash").str();
 require(valid_hash(claimed),8,"manifest_hash");
 {J copy=m;copy.obj().erase("manifest_hash");require(hash(copy)==claimed,8,"manifest_hash");}
 std::set<std::string> ids;
 std::set<fs::path> allowed_files{mpath};
 for(auto&a:m.at("artifacts").arr()){
  keys(a,{"logical_shader_id","variant_key","spirv_path","spirv_sha256","spirv_size","entry_point","target_env","effective_options_hash","layout_abi","required_caps","reflection_path","reflection_sha256","effective_options","target_facts","target_facts_hash"});
  validate_logical_shader_id(a.at("logical_shader_id").str());
  require(ids.insert(a.at("variant_key").str()).second&&valid_hash(a.at("variant_key").str())&&valid_hash(a.at("spirv_sha256").str())&&valid_hash(a.at("effective_options_hash").str()),8,"artifact_identity");
  if(profile=="ncnn-compat"){
   require(a.has("effective_options")&&a.has("target_facts")&&a.has("target_facts_hash"),4,"missing_execution_binding");
   validate_ncnn_options(a.at("effective_options"));
   validate_target_facts(a.at("target_facts"));
   require(a.at("target_env").str()==ncnn_expected_env(a.at("effective_options"),a.at("target_facts")),3,"ncnn_effective_target_mismatch");
   require(valid_hash(a.at("target_facts_hash").str())&&hash(a.at("effective_options"))==a.at("effective_options_hash").str()&&hash(a.at("target_facts"))==a.at("target_facts_hash").str(),8,"execution_binding_hash");
  }else if(a.has("effective_options")||a.has("target_facts")||a.has("target_facts_hash")){
   require(a.has("effective_options")&&a.has("target_facts")&&a.has("target_facts_hash"),4,"partial_execution_binding");
   a.at("effective_options").obj();
   validate_target_facts(a.at("target_facts"));
   require(valid_hash(a.at("target_facts_hash").str())&&hash(a.at("effective_options"))==a.at("effective_options_hash").str()&&hash(a.at("target_facts"))==a.at("target_facts_hash").str(),8,"execution_binding_hash");
  }
  auto p=safe_regular_in(root,a.at("spirv_path").str());
  allowed_files.insert(p);
  auto s=read(p);
  require(int64_t(s.size())==a.at("spirv_size").num()&&sha256(s)==a.at("spirv_sha256").str(),8,"blob_hash_or_size");
  auto spv_w=words(p);
  auto r=reflect(spv_w,a.at("target_env").str());
  require(dump(r.at("layout_abi"))==dump(a.at("layout_abi"))&&dump(r.at("required_caps"))==dump(a.at("required_caps"))&&r.text("entry_point")==a.at("entry_point").str(),7,"manifest_reflection_mismatch");
  if(profile=="ncnn-compat")compat(r,spv_w);
  require(a.has("reflection_path")&&a.has("reflection_sha256"),4,"missing_reflection_binding");
  auto rp=safe_regular_in(root,a.at("reflection_path").str());
  allowed_files.insert(rp);
  auto rbytes=read(rp,16*1024*1024);
  auto rfile=Parser(rbytes).parse();
  require(valid_hash(a.at("reflection_sha256").str())&&sha256(rbytes)==a.at("reflection_sha256").str()&&dump(rfile)==dump(r),8,"reflection_hash_or_content");
 }
 std::set<fs::path> allowed_dirs{base};
 for(const auto&f:allowed_files){
  for(fs::path d=f.parent_path();!d.empty()&&d!=base&&d!=d.root_path();d=d.parent_path())allowed_dirs.insert(d);
 }
 for(const auto&entry:fs::recursive_directory_iterator(file_io_path(base),fs::directory_options::none)){
  auto st=entry.symlink_status();
  require(!fs::is_symlink(st),4,"pack_forbidden_symlink");
  auto canon=strip_trailing_sep(fs::weakly_canonical(entry.path()));
  if(fs::is_directory(st))require(allowed_dirs.count(canon)==1,8,"pack_unexpected_dir");
  else if(fs::is_regular_file(st))require(allowed_files.count(canon)==1,8,"pack_unexpected_file");
  else throw Error(4,"pack_unexpected_entry");
 }
 return m;
}
static J pack(const fs::path&index,const fs::path&artifacts,const fs::path&out){
 auto idx=load(index);keys(idx,{"schema_version","profile_id","profile_version","artifacts"});require(idx.at("schema_version").num()==1,4,"index_schema");
 const auto&profile=idx.at("profile_id").str();
 const auto&profile_ver=idx.at("profile_version").str();
 require((profile=="native-vulkan"&&profile_ver=="1")||(profile=="ncnn-compat"&&profile_ver=="20261020"),3,"unsupported_profile_version");
 const auto&art_list=idx.at("artifacts").arr();
 require(!art_list.empty(),4,"manifest_empty");
 struct PackEntry{std::string variant_key;J artifact;std::string closure_hash;};
 std::vector<PackEntry> packed;packed.reserve(art_list.size());
 std::map<std::string,std::string> payloads;
 for(const auto&i:art_list){
  auto dir=within(artifacts,i.str());
  auto a=load(safe_regular_in(dir,"artifact.json")),receipt=load(safe_regular_in(dir,"receipt.json"));
  keys(receipt,{"profile_id","profile_version","source_closure_hash","toolchain_lock_hash","numeric_profile","effective_source_hash","input_identity"});
  require(receipt.at("profile_id").str()==profile&&receipt.at("profile_version").str()==profile_ver&&receipt.at("toolchain_lock_hash").str()==lockhash(),8,"composition_profile_or_toolchain");
  const auto&sch=receipt.at("source_closure_hash").str();
  require(valid_hash(sch),8,"artifact_receipt_corrupt");
  validate_logical_shader_id(a.at("logical_shader_id").str());
  if(profile=="ncnn-compat"){
   require(a.has("effective_options")&&a.has("target_facts")&&a.has("target_facts_hash"),4,"missing_execution_binding");
   validate_ncnn_options(a.at("effective_options"));
   validate_target_facts(a.at("target_facts"));
   require(a.at("entry_point").str()=="main",7,"ncnn_entry_point_main_required");
   require(a.at("target_env").str()==ncnn_expected_env(a.at("effective_options"),a.at("target_facts")),3,"ncnn_effective_target_mismatch");
   require(valid_hash(a.at("target_facts_hash").str())&&hash(a.at("effective_options"))==a.at("effective_options_hash").str()&&hash(a.at("target_facts"))==a.at("target_facts_hash").str(),8,"execution_binding_hash");
  }
  auto data=read(safe_regular_in(dir,"shader.spv")),reflection=read(safe_regular_in(dir,"reflection.json"));
  require(sha256(data)==a.at("spirv_sha256").str()&&int64_t(data.size())==a.at("spirv_size").num(),8,"artifact_corrupt");
  require(sha256(reflection)==a.at("reflection_sha256").str(),8,"artifact_reflection_corrupt");
  auto blob="blobs/"+a.at("spirv_sha256").str()+".spv",rpath="reflection/"+a.at("reflection_sha256").str()+".json";
  payloads[blob]=std::move(data);payloads[rpath]=std::move(reflection);a["spirv_path"]=blob;a["reflection_path"]=rpath;
  packed.push_back(PackEntry{a.at("variant_key").str(),std::move(a),sch});
 }
 std::sort(packed.begin(),packed.end(),[](const PackEntry&x,const PackEntry&y){return x.variant_key!=y.variant_key?x.variant_key<y.variant_key:x.closure_hash<y.closure_hash;});
 J::A entries,closures;entries.reserve(packed.size());closures.reserve(packed.size());
 for(auto&pe:packed){entries.push_back(std::move(pe.artifact));closures.push_back(std::move(pe.closure_hash));}
 J m=J::O{{"schema_version",1},{"abi_version",J::O{{"major",0},{"minor",1}}},{"profile_id",idx.at("profile_id")},{"profile_version",idx.at("profile_version")},{"required_flags",J::A{}},{"source_closure_hash",hash(closures)},{"toolchain_lock_hash",lockhash()},{"artifacts",entries}};
 m["manifest_hash"]=hash(m);
 if(!arg("reuse").empty()){
  auto out_norm=strip_trailing_sep(fs::absolute(out));
  std::error_code ec;
  auto out_st=fs::symlink_status(file_io_path(out_norm),ec);
  if(!ec&&fs::exists(out_st)){
   require(!fs::is_symlink(out_st)&&fs::is_directory(out_st),9,"immutable_output_exists");
   auto man_st=fs::symlink_status(file_io_path(out_norm/"manifest.json"),ec);
   if(!ec&&fs::exists(man_st)){
    auto existing=verify(out_norm);
    require(dump(existing)==dump(m),8,"reuse_pack_identity");
    reused_existing=true;return existing;
   }
  }
 }
 TempDir tmp(out);for(auto&[rel,data]:payloads)write(tmp.temp/rel,data);save(tmp.temp/"manifest.json",m);verify(tmp.temp);tmp.publish();return m;
}
static J operation(const std::string&cmd){
 if(cmd=="--version-json")return version();
 if(cmd=="hash")return J::O{{"sha256",sha256(read(path(must("file"))))}};
 if(cmd=="doctor"){auto l=load(path(must("lock")));require(hash(l)==hash(source_lock())||hash(l)==lockhash(),8,"doctor_lock_mismatch");return version();}
 if(cmd=="compile"||cmd=="render-ncnn"){
  require(arg("source").empty()&&arg("profile").empty()&&arg("entry").empty(),2,"request_override_conflict");
  if(cmd=="render-ncnn")require(arg("reuse").empty(),2,"reuse_unsupported_for_render_ncnn");
  return compile(path(must("request")),path(must("out-dir")),cmd=="render-ncnn",!arg("reuse").empty(),&reused_existing,true);
 }
 if(cmd=="compile-batch"){require(arg("source").empty()&&arg("profile").empty()&&arg("entry").empty()&&arg("request").empty(),2,"request_override_conflict");return compile_batch(path(must("batch")),path(must("out-dir")));}
 if(cmd=="validate"||cmd=="reflect"||cmd=="lint-abi"){
  auto w=words(path(must("spirv")));auto env=arg("target-env","vulkan1.0");
  if(cmd=="validate"&&arg("profile").empty()){validate(w,env);return J::O{{"validated",true},{"target_env",env}};}
  auto r=reflect(w,env);
  if(cmd=="validate"&&!arg("profile").empty()){auto profile=load(path(arg("profile")));keys(profile,{"profile_id"});require(profile.text("profile_id")=="native-vulkan"||profile.text("profile_id")=="ncnn-compat",3,"validate_profile");if(profile.text("profile_id")=="ncnn-compat")compat(r,w);}
  if(cmd=="lint-abi"){auto profile=load(path(must("profile")));keys(profile,{"profile_id"});require(profile.text("profile_id")=="ncnn-compat"||profile.text("profile_id")=="native-vulkan",3,"lint_profile");if(profile.text("profile_id")=="ncnn-compat")compat(r,w);auto expect=load(path(must("expect")));require(dump(expect)==dump(r.at("layout_abi")),7,"abi_expected_mismatch");}
  if(cmd=="reflect"){auto out_p=path(must("out"));std::error_code ec;auto st=fs::symlink_status(file_io_path(out_p),ec);require(!fs::exists(st)&&(!ec||ec==std::errc::no_such_file_or_directory),9,"immutable_output_exists");save(out_p,r);}
  return r;
 }
 if(cmd=="pack")return pack(path(must("index")),path(must("artifacts")),path(must("out-dir")));
 if(cmd=="verify"||cmd=="inspect"){require(arg("format","json")=="json"||arg("format")=="text",2,"inspect_format");return verify(path(must("pack")));}
 if(cmd=="diff-abi"){auto a=load(path(must("before"))),b=load(path(must("after")));const auto&aa=a.has("layout_abi")?a.at("layout_abi"):a;const auto&bb=b.has("layout_abi")?b.at("layout_abi"):b;aa.obj();bb.obj();require(dump(aa)==dump(bb),7,"abi_changed");return J::O{{"compatible",true},{"layout_hash",hash(aa)}};}
 if(cmd=="reproduce"){
  auto base_dir=path(must("baseline"));
  auto prior=load(safe_regular_in(base_dir,"artifact.json"));
  auto prior_spv=read(safe_regular_in(base_dir,"shader.spv"));
  auto prior_refl=read(safe_regular_in(base_dir,"reflection.json"),16*1024*1024);
  auto prior_receipt=load(safe_regular_in(base_dir,"receipt.json"));
  auto work_dir=path(must("work-dir"));
  auto current=compile(path(must("request")),work_dir,false,false,nullptr,true);
  auto cur_spv=read(safe_regular_in(work_dir,"shader.spv"));
  auto cur_refl=read(safe_regular_in(work_dir,"reflection.json"),16*1024*1024);
  auto cur_receipt=load(safe_regular_in(work_dir,"receipt.json"));
  require(dump(current)==dump(prior)&&cur_spv==prior_spv&&cur_refl==prior_refl&&dump(cur_receipt)==dump(prior_receipt),11,"reproduce_difference");
  return J::O{{"reproduced",true},{"spirv_sha256",current.at("spirv_sha256")}};
 }
 if(cmd=="coverage"){
  auto catalog=load(path(must("catalog")));keys(catalog,{"variants"});
  J::A request_list;auto trace_text=read(path(must("requests")),16*1024*1024);
  try{auto requests=Parser(trace_text).parse();keys(requests,{"requests"});request_list=requests.at("requests").arr();}
  catch(const Error&){std::istringstream lines(trace_text);std::string line;while(std::getline(lines,line)){if(line.find_first_not_of(" \t\r")==std::string::npos)continue;request_list.push_back(Parser(line).parse());require(request_list.size()<=65536,4,"trace_record_limit");}}
  auto m=verify(path(must("pack")));std::set<std::string>available,observed;std::map<std::string,std::set<std::string>> observed_conditions;
  for(auto&a:m.at("artifacts").arr())available.insert(a.text("variant_key"));
  J::A missing,untested,untested_conditions;
  for(auto&r:request_list){keys(r,{"variant_key","conditions"});auto k=r.text("variant_key");require(valid_hash(k),4,"trace_variant_key");observed.insert(k);if(!available.count(k))missing.push_back(k);if(r.has("conditions"))for(auto&c:r.at("conditions").arr())observed_conditions[k].insert(c.str());}
  for(auto&v:catalog.at("variants").arr()){keys(v,{"variant_key","declared_conditions","fallback"});auto k=v.text("variant_key");require(valid_hash(k),4,"catalog_variant_key");if(v.has("fallback")){const auto&fb=v.at("fallback").str();require(fb=="runtime-compiler"||fb=="unsupported",4,"catalog_fallback_invalid");}if(!available.count(k))missing.push_back(k);if(!observed.count(k))untested.push_back(k);for(auto&c:v.at("declared_conditions").arr())if(!observed_conditions[k].count(c.str()))untested_conditions.push_back(J::O{{"variant_key",k},{"condition",c.str()}});}
  J report=J::O{{"missing",missing},{"declared_untested",untested},{"declared_conditions_untested",untested_conditions},{"observed_requests",int64_t(request_list.size())},{"device_qualification",false}};
  if(!missing.empty()||(!arg("strict").empty()&&(!untested.empty()||!untested_conditions.empty()))){throw ErrorWithResult(10,"coverage_not_closed",report);}return report;
 }
 throw Error(2,"unknown_command");
}
static int run_main(int argc,char**argv){std::locale::global(std::locale::classic());std::setlocale(LC_NUMERIC,"C");std::string cmd=argc>1?argv[1]:"--help";int code=0;J result;std::string cause;std::string text_output;try{for(int i=2;i<argc;i++){std::string k=argv[i];require(k.rfind("--",0)==0,2,"argument_syntax");k=k.substr(2);require(!args.count(k),2,"duplicate_argument");static const std::set<std::string> allowed={"lock","request","batch","out-dir","spirv","target-env","out","profile","expect","index","artifacts","pack","format","before","after","catalog","requests","baseline","work-dir","file","jobs","report","diagnostics-json","offline","strict","reuse","source","entry"};require(allowed.count(k),2,"unknown_argument");if(k=="offline"||k=="strict"||k=="reuse")args[k]="true";else{require(i+1<argc,2,"argument_value");args[k]=argv[++i];}}if(args.count("jobs")){static const std::regex jobs_re("[0-9]{1,2}");require(std::regex_match(arg("jobs"),jobs_re),2,"jobs_range");int n=std::stoi(arg("jobs"));require(n>=1&&n<=64,2,"jobs_range");}if(cmd=="--help"||cmd=="help"){std::cout<<"mgst 0.1 host-only\n--version-json | doctor --lock FILE [--offline]\ncompile/render-ncnn --request FILE --out-dir NEW_DIR\ncompile-batch --batch FILE --out-dir DIR [--jobs 1..64] [--reuse]\nvalidate --spirv FILE --target-env vulkan1.0|vulkan1.1|vulkan1.2|vulkan1.3\nreflect --spirv FILE --out FILE [--target-env ENV]\nlint-abi --spirv FILE --profile FILE --expect FILE\npack --index FILE --artifacts DIR --out-dir NEW_DIR\nverify/inspect --pack DIR | diff-abi --before FILE --after FILE\ncoverage --catalog FILE --requests FILE --pack DIR [--strict]\nreproduce --request FILE --baseline DIR --work-dir NEW_DIR\nAll commands: --report FILE --diagnostics-json FILE --jobs 1..64 --offline [compile/compile-batch/pack: --reuse verifies exact existing identity]\nOutputs are immutable. JSON supports safe integers and typed bit strings, no floating numbers.\n";return 0;}result=operation(cmd);if(cmd=="inspect"&&arg("format","json")=="text"){std::ostringstream os;os<<result.at("profile_id").str()<<"/"<<result.at("profile_version").str()<<"\n";for(auto&a:result.at("artifacts").arr())os<<a.at("logical_shader_id").str()<<" "<<a.at("spirv_sha256").str()<<" "<<a.at("spirv_size").num()<<" bytes\n";text_output=os.str();}}catch(const ErrorWithResult&e){code=e.code;cause=e.what();result=e.detail;}catch(const Error&e){code=e.code;cause=e.what();}catch(const fs::filesystem_error&e){code=9;cause=e.what();}catch(const std::exception&e){code=12;cause=e.what();}J report=J::O{{"operation",cmd},{"phase",cmd},{"status",code?"FAIL":"PASS"},{"exit_code",code},{"cause_code",cause},{"reused_existing",reused_existing},{"toolchain_lock_hash",lockhash()},{"result",result}};std::vector<fs::path> written_reports;bool report_failed=false;for(auto k:{"report","diagnostics-json"})if(!arg(k).empty())try{auto destination=path(arg(k));save(destination,report);written_reports.push_back(destination);}catch(const std::exception&e){std::cerr<<e.what()<<"\n";report_failed=true;if(!code){code=9;report["status"]="FAIL";report["exit_code"]=9;report["cause_code"]="report_io_failed";}}if(report_failed)for(auto&destination:written_reports)try{save(destination,report);}catch(const std::exception&e){std::cerr<<e.what()<<"\n";}if(cmd=="inspect"&&arg("format","json")=="text"&&!code)std::cout<<text_output;else std::cout<<dump(report)<<"\n";return code;}

#ifdef _WIN32
int wmain(int argc,wchar_t** argv){std::vector<std::string> storage;storage.reserve(argc);for(int i=0;i<argc;i++){int n=int(wcslen(argv[i]));int size=WideCharToMultiByte(CP_UTF8,WC_ERR_INVALID_CHARS,argv[i],n,nullptr,0,nullptr,nullptr);if(size<=0&&n)return 2;std::string s(size,'\0');if(size)WideCharToMultiByte(CP_UTF8,WC_ERR_INVALID_CHARS,argv[i],n,s.data(),size,nullptr,nullptr);storage.push_back(std::move(s));}std::vector<char*> utf8;for(auto&s:storage)utf8.push_back(s.data());return run_main(argc,utf8.data());}
#else
int main(int argc,char**argv){return run_main(argc,argv);}
#endif
