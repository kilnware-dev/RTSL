# RTSL

RTSL is a shader programming language derived from [Cinnabar](https://github.com/kilnware-dev/Cinnabar). It is designed to integrate shader development with native application development while remaining independent of a particular graphics backend.

## Example

```rtsl
struct Point {
    vec3 position;
    vec3 color;
};

struct Vertex : Position {
    vec3 color;
};

#["stage": "vertex"]
fn main(Point point) -> Vertex {
    Vertex result;
    result.position = vec4(point.position, 1.0);
    result.color = point.color;
    return result;
}

#["stage": "fragment"]
fn main(Vertex vertex) -> vec4 {
    return vec4(vertex.color, 1.0);
}
```

## Language design

- Familiar Cinnabar-inspired syntax with shader-specific types and operations.
- Shader stage entry points declared through attributes.
- Typed interfaces between shader stages.
- Compiler-assigned interface locations and resource bindings.
- A backend-independent intermediate representation.

## Integration with Cinnabar

RTSL can generate semantic interfaces for consumption by Crucible. A Cinnabar project can import a shader directly:

```cinnabar
include "shader.rtsl";
import "shader.rtsl";
```

The generated CBI exposes shader declarations and metadata to the host application, so the two sides can share types and vertex layout information without duplicate declarations.

[Rutile](https://github.com/kilnware-dev/Rutile) uses this integration for its rendering backends and examples.

## Building the compiler

RTSL is written in Cinnabar and is built using [Crucible](https://github.com/kilnware-dev/Crucible). Install Crucible and prepare the matching standard-library artifacts first. The RTSL project expects the shared libraries in a sibling `libs/` directory.

From the RTSL repository root:

```text
crucible --batch build cinnabar.yaml rtslc
```

The compiler is produced in `.build/debug/` using the default profile.

Once `rtslc` is available, compile a shader to RTSL IR:

```text
rtslc shader.rtsl -o shader.rtslir
```

RTSL IR is not SPIR-V or native machine code. A backend can consume it and produce the appropriate target representation.

## Testing and editor support

In the Crucible workspace terminal, use `test rtslc` to run the compiler's native tests with a test-enabled profile.

The repository also includes an RTSL language server (`rtsl-lsp`) and a separate [Visual Studio extension](tools/rtsl-vsix).

## Documentation

- [Language specification](docs/spec)
- [Intermediate representation](docs/ir/format.txt)

RTSL is under active development. The language specification, compiler, and backend support are evolving together.
